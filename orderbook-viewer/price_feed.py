#!/usr/bin/env python3
"""Live ETH/USD price feed for the time-series views.

Two sources, polled server-side (no browser CORS limit, one shared poll for all viewers):
  - CEX median: the median last price across Binance, Coinbase and Kraken, every ~1s. This
    is the "true" off-chain price the propAMM on L2 ultimately tracks.
  - On-chain mid: the Uniswap v3 USDC/WETH 0.05% pool mid from slot0, refreshed per new block
    (~12s), via RPC_ETH.

A rolling ~1h history is written atomically to <public>/price/eth.json (served same-origin at
/pro/price/eth.json), so the viewer's chart backfills on load and updates ~1s without any
cross-origin request (the page CSP only allows 'self').
"""
import argparse, json, os, time, urllib.request
from collections import deque
from pathlib import Path

UA = {'User-Agent': 'cowpro-price-feed/1.0', 'Accept': 'application/json'}
# Uniswap v3 USDC/WETH 0.05% pool (mainnet); slot0() → sqrtPriceX96.
UNI_POOL = '0x88e6A0c2dDD26FEEb64F039a2c41296FcB3f5640'
SLOT0 = '0x3850c7bd'
CEX_MAX = 3600   # ~1h at 1s
UNI_MAX = 600
# Historic ranges beyond the live ~1h buffer: Binance klines (keyless, one close per bucket).
# key → (interval, limit) covering ~24h / ~7d / ~30d.
HIST = {'d1': ('5m', 288), 'd7': ('1h', 168), 'd30': ('4h', 180)}
HIST_EVERY = 300.0   # refetch the historic series every ~5min

# CoW settlements (GPv2) for ETH/stable, over the live ~1h window, keyed off on-chain Trade events.
SETTLEMENT = '0x9008D19f58AAbD9eD0D60971565AA8510560ab41'   # same address on every CoW chain
# keccak256("Trade(address,address,address,uint256,uint256,uint256,bytes)")
TRADE_TOPIC = '0xa07a543ab8a018198e99ca0184c93fe9050a79400a0a723441f84de1d972cc17'
# keccak256("Settlement(address)") — carries the solver that settled the batch (indexed).
SETTLE_TOPIC = '0x40338ce1a7c49204f0099533b1e9a7ee0a3d261f84974ab7af36105b8c4e9db4'
# CoW CMS: authoritative solver name ↔ address map (the explorer's source). Keyed per chain/env.
CMS_SOLVERS_URL = ('https://cms.cow.fi/api/solvers?fields[0]=displayName'
                   '&populate[solver_networks][fields][0]=address'
                   '&populate[solver_networks][populate][network][fields][0]=chainId'
                   '&pagination[pageSize]=200')
SOLVERS_EVERY = 1800.0   # refresh the solver name map every ~30min
WETH_ADDR = '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2'
STABLES = {'0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48': ('USDC', 6),
           '0xdac17f958d2ee523a2206206994597c13d831ec7': ('USDT', 6),
           '0x6b175474e89094c44da98b954eedeac495271d0f': ('DAI', 18)}
SETTLE_EVERY = 15.0      # scan for new settlements every ~15s
SETTLE_LOOKBACK = 320    # blocks (~1h) scanned on first run
SETTLE_CHUNK = 120       # eth_getLogs block window per request
SETTLE_MAX_AGE = 3600_000  # keep ~1h of settlements (ms)


def _get(url, timeout=4):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.load(r)


def _binance():
    return float(_get('https://api.binance.com/api/v3/ticker/price?symbol=ETHUSDT')['price'])


def _coinbase():
    return float(_get('https://api.coinbase.com/v2/prices/ETH-USD/spot')['data']['amount'])


def _kraken():
    res = _get('https://api.kraken.com/0/public/Ticker?pair=ETHUSD')['result']
    return float(next(iter(res.values()))['c'][0])


def _median(values):
    vals = sorted(values)
    n = len(vals)
    if not n:
        return None
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


def _cex_median():
    prices = []
    for fn in (_binance, _coinbase, _kraken):
        try:
            p = fn()
            if p and p > 0:
                prices.append(p)
        except Exception:
            pass
    return _median(prices), len(prices)


def _rpc(url, data):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'eth_call',
                       'params': [{'to': UNI_POOL, 'data': data}, 'latest']}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r).get('result')


def _block(url):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'eth_blockNumber', 'params': []}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=8) as r:
        return int(json.load(r).get('result', '0x0'), 16)


def _klines(interval, limit):
    rows = _get(f'https://api.binance.com/api/v3/klines?symbol=ETHUSDT&interval={interval}&limit={limit}', timeout=8)
    # each row: [openTime, open, high, low, close, ...] → [openTime(ms), close]
    return [[int(r[0]), round(float(r[4]), 4)] for r in rows]


def _history():
    out = {}
    for key, (interval, limit) in HIST.items():
        try:
            out[key] = _klines(interval, limit)
        except Exception:
            pass
    return out


def _uni_mid(url):
    raw = _rpc(url, SLOT0)
    sx = int(raw[2:66], 16) if raw else 0
    if not sx:
        return None
    sp = sx / (2 ** 96)
    return round(1e12 / (sp * sp), 4) if sp else None   # USDC 6dec / WETH 18dec → 1e12


def _settlement_logs(url, frm, to, topics=None):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'eth_getLogs',
                       'params': [{'address': SETTLEMENT, 'topics': topics or [TRADE_TOPIC],
                                   'fromBlock': hex(frm), 'toBlock': hex(to)}]}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r).get('result') or []


def _cms_solvers():
    """CoW CMS → {solver address (lowercase) → display name} for mainnet (all environments)."""
    out = {}
    for it in (_get(CMS_SOLVERS_URL, timeout=12).get('data') or []):
        a = it.get('attributes', it)
        name = a.get('displayName')
        nets = a.get('solver_networks') or {}
        for n in (nets.get('data') if isinstance(nets, dict) else nets) or []:
            na = n.get('attributes', n)
            net = na.get('network') or {}
            net = (net.get('data') or {}).get('attributes', net) if isinstance(net, dict) else {}
            if name and na.get('address') and net.get('chainId') == 1:
                out[na['address'].lower()] = name
    return out


def _block_time_ms(url, blk):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'eth_getBlockByNumber',
                       'params': [hex(blk), False]}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=8) as r:
        res = json.load(r).get('result') or {}
    return int(res.get('timestamp', '0x0'), 16) * 1000


def _decode_trade(lg):
    """GPv2 Trade log → an ETH/stable settlement {blk,side,exec,vol,quote,dec,uid}, or None."""
    d = lg['data'][2:]
    w = lambda i: d[i * 64:(i + 1) * 64]
    sell = '0x' + w(0)[-40:]
    buy = '0x' + w(1)[-40:]
    sell_amt, buy_amt = int(w(2), 16), int(w(3), 16)
    off = int(w(5), 16) * 2                      # byte offset of the orderUid bytes (chars)
    ulen = int(d[off:off + 64], 16)
    uid = '0x' + d[off + 64:off + 64 + ulen * 2]
    s, b = sell.lower(), buy.lower()
    if s == WETH_ADDR and b in STABLES:
        sym, dec = STABLES[b]; vol = buy_amt / 10 ** dec; px = vol / (sell_amt / 1e18); side = 'sell'
    elif b == WETH_ADDR and s in STABLES:
        sym, dec = STABLES[s]; vol = sell_amt / 10 ** dec; px = vol / (buy_amt / 1e18); side = 'buy'
    else:
        return None
    if not (px > 0 and vol >= 1 and sell_amt > 0 and buy_amt > 0):
        return None
    return {'blk': int(lg['blockNumber'], 16), 'side': side, 'exec': round(px, 2),
            'vol': round(vol), 'quote': sym, 'dec': dec, 'uid': uid}


def _order_limit(uid, side, dec):
    """Signed limit price (stable per ETH) for an order, from the orderbook API; None on failure."""
    try:
        o = _get('https://api.cow.fi/mainnet/api/v1/orders/' + uid, timeout=8)
        sa, ba = int(o['sellAmount']), int(o['buyAmount'])
        if side == 'sell':      # sold WETH → min stable/ETH willing to accept
            return round((ba / 10 ** dec) / (sa / 1e18), 2)
        return round((sa / 10 ** dec) / (ba / 1e18), 2)   # bought WETH → max stable/ETH
    except Exception:
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=1.0)
    args = parser.parse_args()
    rpc = os.environ.get('RPC_ETH', '')
    out_dir = args.public / 'price'
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / 'eth.json'
    hist_out = out_dir / 'eth-hist.json'
    settle_out = out_dir / 'eth-settlements.json'
    cex = deque(maxlen=CEX_MAX)
    uni = deque(maxlen=UNI_MAX)
    last_block = 0
    hist = {}
    settles = []           # [{t,side,exec,limit,vol,quote,uid,dec}], newest kept ~1h
    seen = set()           # order uids already captured
    by_uid = {}            # uid → trade dict (so a re-scan can backfill the solver on reloaded trades)
    block_ts = {}          # block number → ms
    scan_state = {'last': 0}
    solver_names = {}      # solver address (lowercase) → display name (from the CoW CMS)
    # Reload prior history so a restart never starts the chart blank (caching: keep previous data).
    if out.exists():
        try:
            prior = json.loads(out.read_bytes())
            cex.extend(prior.get('cex', [])[-CEX_MAX:])
            uni.extend(prior.get('onchain', [])[-UNI_MAX:])
            last_block = uni[-1]['block'] if uni else 0
        except Exception:
            pass
    if hist_out.exists():
        try:
            hist = {k: v for k, v in json.loads(hist_out.read_bytes()).items() if k in HIST}
        except Exception:
            pass
    if settle_out.exists():
        try:
            for t in json.loads(settle_out.read_bytes()).get('trades', []):
                if t.get('uid') and t['uid'] not in seen:
                    seen.add(t['uid'])
                    d = {**t, 'dec': 6}; settles.append(d); by_uid[t['uid']] = d   # re-scan backfills solver
        except Exception:
            pass
    last_write = 0.0
    last_hist = 0.0
    last_settle = 0.0
    last_solvers = 0.0

    def write_settlements(now, latest):
        frm = scan_state['last'] + 1 if scan_state['last'] else max(1, latest - SETTLE_LOOKBACK)
        blk, failed = min(frm, latest), False
        while blk <= latest:
            to = min(blk + SETTLE_CHUNK - 1, latest)
            try:
                logs = _settlement_logs(rpc, blk, to, [[TRADE_TOPIC, SETTLE_TOPIC]])
            except Exception:
                failed = True
                break
            solver_of = {lg['transactionHash']: '0x' + lg['topics'][1][-40:]
                         for lg in logs if lg.get('topics') and lg['topics'][0] == SETTLE_TOPIC}
            for lg in logs:
                if not lg.get('topics') or lg['topics'][0] != TRADE_TOPIC:
                    continue
                t = _decode_trade(lg)
                if not t:
                    continue
                if t['uid'] in seen:                                  # reloaded/known → backfill solver only
                    ex = by_uid.get(t['uid'])
                    if ex and not ex.get('solverAddr'):
                        ex['solverAddr'] = solver_of.get(lg['transactionHash'])
                    continue
                seen.add(t['uid'])
                if t['blk'] not in block_ts:
                    try:
                        block_ts[t['blk']] = _block_time_ms(rpc, t['blk'])
                    except Exception:
                        block_ts[t['blk']] = now
                t['t'] = block_ts[t['blk']]
                t['solverAddr'] = solver_of.get(lg['transactionHash'])
                settles.append(t); by_uid[t['uid']] = t
            blk = to + 1
        scan_state['last'] = (blk - 1) if failed else latest   # retry a failed range next cycle
        for t in [x for x in settles if 'limit' not in x][:25]:
            t['limit'] = _order_limit(t['uid'], t['side'], t.get('dec', 6))
        cutoff = now - SETTLE_MAX_AGE
        settles[:] = [t for t in settles if t.get('t', now) >= cutoff]
        liveuids = {t['uid'] for t in settles}
        seen.intersection_update(liveuids)
        for u in [u for u in by_uid if u not in liveuids]:
            del by_uid[u]
        live = {t['blk'] for t in settles if 'blk' in t}
        for k in [k for k in block_ts if k not in live]:
            del block_ts[k]
        sname = lambda t: solver_names.get((t.get('solverAddr') or '').lower()) if t.get('solverAddr') else None
        body = json.dumps({'as_of': now, 'pair': 'ETH/USD', 'source': 'CoW GPv2 settlements',
                           'trades': [{'t': t['t'], 'side': t['side'], 'exec': t['exec'],
                                       'limit': t.get('limit'), 'vol': t['vol'], 'quote': t['quote'],
                                       'uid': t['uid'], 'solver': sname(t), 'solverAddr': t.get('solverAddr')}
                                      for t in settles if 't' in t]},
                          separators=(',', ':')).encode()
        tmp = settle_out.with_suffix('.tmp')
        tmp.write_bytes(body)
        os.replace(tmp, settle_out)

    def write_hist(now):
        fresh = _history()
        for k, v in fresh.items():
            if v:
                hist[k] = v   # keep last-good for any range Binance failed on
        if not hist:
            return
        body = json.dumps({'as_of': now, 'pair': 'ETH/USD',
                           'source': 'Binance ETHUSDT klines', **hist},
                          separators=(',', ':')).encode()
        tmp = hist_out.with_suffix('.tmp')
        tmp.write_bytes(body)
        os.replace(tmp, hist_out)
    print(f'price feed → {out}  interval={args.interval}s', flush=True)
    while True:
        now = int(time.time() * 1000)
        if time.time() - last_solvers >= SOLVERS_EVERY:
            try:
                fresh = _cms_solvers()
                if fresh:
                    solver_names.clear(); solver_names.update(fresh)
            except Exception:
                pass
            last_solvers = time.time()
        price, sources = _cex_median()
        if price is not None:
            cex.append({'t': now, 'p': round(price, 4), 'n': sources})
        # On-chain mid only on a new block (cheap; ~12s cadence).
        block = None
        if rpc:
            try:
                block = _block(rpc)
            except Exception:
                block = None
            if block and block > last_block:
                try:
                    mid = _uni_mid(rpc)
                    if mid:
                        uni.append({'t': now, 'p': mid, 'block': block})
                except Exception:
                    pass
                last_block = block
        if rpc and block and time.time() - last_settle >= SETTLE_EVERY:
            try:
                write_settlements(now, block)
            except Exception:
                pass
            last_settle = time.time()
        if time.time() - last_hist >= HIST_EVERY:
            try:
                write_hist(now)
            except Exception:
                pass
            last_hist = time.time()
        if time.time() - last_write >= max(0.5, args.interval):
            latest = {'cex': cex[-1]['p'] if cex else None,
                      'onchain': uni[-1]['p'] if uni else None, 't': now}
            body = json.dumps({'as_of': now, 'pair': 'ETH/USD',
                               'sources': {'cex': 'median(Binance,Coinbase,Kraken)',
                                           'onchain': 'Uniswap v3 USDC/WETH 0.05%'},
                               'cex': list(cex), 'onchain': list(uni), 'latest': latest},
                              separators=(',', ':')).encode()
            tmp = out.with_suffix('.tmp')
            tmp.write_bytes(body)
            os.replace(tmp, out)
            last_write = time.time()
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
