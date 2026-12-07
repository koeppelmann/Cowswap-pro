#!/usr/bin/env python3
"""Live ETH/USD price feed + CoW settlement stream for the time-series views.

Polled server-side (no browser CORS limit, one shared poll for all viewers):
  - CEX median: median last price across Binance, Coinbase and Kraken, fetched in
    parallel every ~1s on the main loop.
  - On-chain mid: Uniswap v3 USDC/WETH 0.05% pool mid from slot0, refreshed per new
    block (~12s) on a background thread and stamped with the block's canonical timestamp.
  - CoW settlements: GPv2 Trade + Settlement events scanned every ~15s on a background
    thread, enriched with signed limits (CoW orderbook API) and solver display names
    (CoW CMS, ~30min refresh) -> public/price/eth-settlements.json.
  - Historic klines: Binance 24h / 7d / 30d series refreshed every ~5min on a background
    thread -> public/price/eth-hist.json.

A rolling 1h history is written atomically to <public>/price/eth.json (served same-origin
at /pro/price/eth.json), so the viewer's chart backfills on load and updates ~1s without
any cross-origin request (the page CSP only allows 'self').
"""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import threading
import time
import urllib.request
import uuid

UA = {'User-Agent': 'cowpro-price-feed/1.0', 'Accept': 'application/json'}
# Uniswap v3 USDC/WETH 0.05% pool (mainnet); slot0() -> sqrtPriceX96.
UNI_POOL = '0x88e6A0c2dDD26FEEb64F039a2c41296FcB3f5640'
SLOT0 = '0x3850c7bd'
WINDOW_MS = 3600 * 1000  # rolling 1h window for both CEX and on-chain buffers
CEX_MAX = 3600           # ~1h at 1s
UNI_MAX = 400            # >1h at ~12s/block
MAX_BODY_BYTES = 4 * 1024 * 1024
# Historic ranges beyond the live 1h buffer: Binance klines (keyless, one close per bucket).
HIST = {'d1': ('5m', 288), 'd7': ('1h', 168), 'd30': ('4h', 180)}
HIST_EVERY = 300.0       # refetch the historic series every ~5min
UNI_POLL_EVERY = 4.0     # check for a new Ethereum block every ~4s

# CoW settlements (GPv2) for ETH/stable, over the live ~1h window, keyed off on-chain Trade events.
SETTLEMENT = '0x9008D19f58AAbD9eD0D60971565AA8510560ab41'   # same address on every CoW chain
# keccak256("Trade(address,address,address,uint256,uint256,uint256,bytes)")
TRADE_TOPIC = '0xa07a543ab8a018198e99ca0184c93fe9050a79400a0a723441f84de1d972cc17'
# keccak256("Settlement(address)") — carries the solver that settled the batch (indexed).
SETTLE_TOPIC = '0x40338ce1a7c49204f0099533b1e9a7ee0a3d261f84974ab7af36105b8c4e9db4'
# CoW CMS: authoritative solver name <-> address map (the explorer's source). Keyed per chain/env.
CMS_SOLVERS_URL = ('https://cms.cow.fi/api/solvers?fields[0]=displayName'
                   '&populate[solver_networks][fields][0]=address'
                   '&populate[solver_networks][populate][network][fields][0]=chainId'
                   '&pagination[pageSize]=200')
SOLVERS_EVERY = 1800.0   # refresh the solver name map every ~30min
WETH_ADDR = '0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2'
STABLES = {'0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48': ('USDC', 6),
           '0xdac17f958d2ee523a2206206994597c13d831ec7': ('USDT', 6),
           '0x6b175474e89094c44da98b954eedeac495271d0f': ('DAI', 18)}
SETTLE_EVERY = 15.0              # steady-state scan for new settlements every ~15s
SETTLE_BACKFILL_EVERY = 2.0      # shorter cadence while backfilling older 24h history
SETTLE_LOOKBACK_FAST = 320       # blocks (~1h) scanned immediately on first run
SETTLE_LOOKBACK_24H = 7200       # blocks (~24h at 12s/block) for full 24h fill view
SETTLE_LOOKBACK = SETTLE_LOOKBACK_24H
SETTLE_CHUNK = 120               # eth_getLogs block window per request
SETTLE_BACKFILL_CHUNKS = 8       # backward chunks (~960 blocks ≈ 3.2h) per backfill tick
SETTLE_MAX_AGE = 24 * 3600_000   # keep 24h of settlements (ms)
SETTLE_LIMIT_BATCH = 40          # signed-limit lookups per tick (largest volume first)


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url, timeout=3.5):
    with _opener().open(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        raw = r.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError('price_feed_response_too_large')
    return json.loads(raw)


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


def _cex_median(pool=None):
    fns = (_binance, _coinbase, _kraken)
    prices = []
    if pool is not None:
        futures = [pool.submit(fn) for fn in fns]
        try:
            for fut in as_completed(futures, timeout=4.0):
                try:
                    p = fut.result()
                    if p and p > 0:
                        prices.append(p)
                except Exception:
                    pass
        except TimeoutError:
            pass
    else:
        for fn in fns:
            try:
                p = fn()
                if p and p > 0:
                    prices.append(p)
            except Exception:
                pass
    return _median(prices), len(prices)


def _rpc_call(url, method, params, timeout=8):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()
    req = urllib.request.Request(url, data=body, headers={**UA, 'Content-Type': 'application/json'})
    with _opener().open(req, timeout=timeout) as r:
        raw = r.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError('price_feed_rpc_too_large')
    decoded = json.loads(raw)
    if decoded.get('error'):
        raise RuntimeError('price_feed_rpc_error')
    return decoded.get('result')


def _latest_block(url):
    header = _rpc_call(url, 'eth_getBlockByNumber', ['latest', False])
    if not isinstance(header, dict) or not header.get('number') or not header.get('timestamp'):
        return None, None, None
    return int(header['number'], 16), int(header['timestamp'], 16) * 1000, header.get('hash')


def _uni_mid(url, block_tag='latest'):
    raw = _rpc_call(url, 'eth_call', [{'to': UNI_POOL, 'data': SLOT0}, block_tag])
    if not isinstance(raw, str) or len(raw) < 66 or not raw.startswith('0x'):
        return None
    sx = int(raw[2:66], 16)
    if not sx:
        return None
    sp = sx / (2 ** 96)
    return round(1e12 / (sp * sp), 4) if sp else None   # USDC 6dec / WETH 18dec -> 1e12


def _klines(interval, limit):
    rows = _get(f'https://api.binance.com/api/v3/klines?symbol=ETHUSDT&interval={interval}&limit={limit}', timeout=8)
    # each row: [openTime, open, high, low, close, ...] -> [openTime(ms), close]
    return [[int(r[0]), round(float(r[4]), 4)] for r in rows]


def _history():
    out = {}
    for key, (interval, limit) in HIST.items():
        try:
            out[key] = _klines(interval, limit)
        except Exception:
            pass
    return out


def _settlement_logs(url, frm, to, topics=None):
    return _rpc_call(url, 'eth_getLogs', [{
        'address': SETTLEMENT,
        'topics': topics or [TRADE_TOPIC],
        'fromBlock': hex(frm),
        'toBlock': hex(to),
    }], timeout=15) or []


def _cms_solvers():
    """CoW CMS -> {solver address (lowercase) -> display name} for mainnet (all environments)."""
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
    res = _rpc_call(url, 'eth_getBlockByNumber', [hex(blk), False], timeout=8) or {}
    return int(res.get('timestamp', '0x0'), 16) * 1000


def _decode_trade(lg):
    """GPv2 Trade log -> an ETH/stable settlement {blk,side,exec,vol,quote,dec,uid}, or None."""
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
        if side == 'sell':      # sold WETH -> min stable/ETH willing to accept
            return round((ba / 10 ** dec) / (sa / 1e18), 2)
        return round((sa / 10 ** dec) / (ba / 1e18), 2)   # bought WETH -> max stable/ETH
    except Exception:
        return None


def _atomic_write(path, body):
    tmp = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        tmp.write_bytes(body)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _trim_window(series, cutoff_ms):
    while series and series[0].get('t', 0) < cutoff_ms:
        series.popleft()


def _poll_uni_once(rpc, last_block):
    """Fetch Uniswap v3 mid for the latest block if newer than last_block.
    Returns (new_point_or_None, updated_last_block, latest_block_seen). Never advances
    last_block when _uni_mid fails so the block can be retried on the next tick."""
    block, block_ts_ms, block_hash = _latest_block(rpc)
    if not block:
        return None, last_block, None
    if block <= last_block:
        return None, last_block, block
    tag = {'blockHash': block_hash} if block_hash else hex(block)
    try:
        mid = _uni_mid(rpc, tag)
    except Exception:
        mid = _uni_mid(rpc, 'latest')
    if mid is None:
        return None, last_block, block
    return {'t': block_ts_ms, 'p': mid, 'block': block}, block, block


def _scan_settlement_chunks(rpc, frm, to, settles, seen, by_uid, block_ts, latest_blk, latest_ts_ms):
    """Scan [frm, to] forward in SETTLE_CHUNK slices. Returns (ok, last_completed_blk)."""
    blk, last_ok = frm, frm - 1
    new_trades = []
    while blk <= to:
        c_to = min(blk + SETTLE_CHUNK - 1, to)
        try:
            logs = _settlement_logs(rpc, blk, c_to, [[TRADE_TOPIC, SETTLE_TOPIC]])
        except Exception:
            _finalize_new_trades(rpc, new_trades, settles, by_uid, block_ts, latest_blk, latest_ts_ms)
            return False, last_ok
        _ingest_logs(logs, new_trades, seen, by_uid, block_ts)
        last_ok = c_to
        blk = c_to + 1
    _finalize_new_trades(rpc, new_trades, settles, by_uid, block_ts, latest_blk, latest_ts_ms)
    return True, last_ok


def _ingest_logs(logs, new_trades, seen, by_uid, block_ts):
    solver_of = {lg['transactionHash']: '0x' + lg['topics'][1][-40:].lower()
                 for lg in logs if lg.get('topics') and lg['topics'][0] == SETTLE_TOPIC}
    for lg in logs:
        if not lg.get('topics') or lg['topics'][0] != TRADE_TOPIC:
            continue
        t = _decode_trade(lg)
        if not t:
            continue
        if lg.get('blockTimestamp') and t['blk'] not in block_ts:
            try:
                block_ts[t['blk']] = int(lg['blockTimestamp'], 16) * 1000
            except Exception:
                pass
        if t['uid'] in seen:                                  # reloaded/known -> backfill solver & blk only
            ex = by_uid.get(t['uid'])
            if ex:
                if not ex.get('solverAddr'):
                    ex['solverAddr'] = solver_of.get(lg['transactionHash'])
                if not ex.get('blk'):
                    ex['blk'] = t['blk']
            continue
        seen.add(t['uid'])
        t['solverAddr'] = solver_of.get(lg['transactionHash'])
        new_trades.append(t)


def _finalize_new_trades(rpc, new_trades, settles, by_uid, block_ts, latest_blk, latest_ts_ms):
    if not new_trades:
        return
    missing_blks = sorted({t['blk'] for t in new_trades if t['blk'] not in block_ts})
    if missing_blks:
        with ThreadPoolExecutor(max_workers=min(6, len(missing_blks))) as pool:
            futs = {pool.submit(_block_time_ms, rpc, b): b for b in missing_blks}
            for fut, b in futs.items():
                try:
                    ts = fut.result()
                    block_ts[b] = ts if ts > 0 else latest_ts_ms - max(0, latest_blk - b) * 12_000
                except Exception:
                    block_ts[b] = latest_ts_ms - max(0, latest_blk - b) * 12_000
    for t in new_trades:
        t['t'] = block_ts[t['blk']]
        settles.append(t)
        by_uid[t['uid']] = t


def _backfill_limits(settles, batch=SETTLE_LIMIT_BATCH):
    """Fetch signed limit prices for missing trades, prioritizing largest trade volume first."""
    missing = sorted([x for x in settles if 'limit' not in x], key=lambda x: -(x.get('vol') or 0))[:batch]
    if not missing:
        return
    with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
        futs = {pool.submit(_order_limit, t['uid'], t['side'], t.get('dec', 6)): t for t in missing}
        for fut, t in futs.items():
            try:
                t['limit'] = fut.result()
            except Exception:
                t['limit'] = None


def step_settlements(rpc, now, latest, settles, seen, by_uid, block_ts, scan_state, solver_names, settle_out):
    """Advance live head scan + progressive 24h backward backfill, enrich limits, prune, and write JSON.
    Returns True while historical backfill or limit enrichment still has work pending."""
    target_earliest = max(1, latest - SETTLE_LOOKBACK_24H)
    # 1. Head scan: always capture the latest ~1h (or delta since last) immediately so live view never waits.
    if not scan_state.get('last'):
        head_from = max(target_earliest, latest - SETTLE_LOOKBACK_FAST)
        ok, last_ok = _scan_settlement_chunks(rpc, head_from, latest, settles, seen, by_uid, block_ts, latest, now)
        if last_ok >= head_from:
            scan_state['last'] = latest if ok else last_ok
            if not scan_state.get('earliest') or scan_state['earliest'] > head_from:
                scan_state['earliest'] = head_from
    elif latest > scan_state['last']:
        head_from = max(target_earliest, scan_state['last'] + 1)
        ok, last_ok = _scan_settlement_chunks(rpc, head_from, latest, settles, seen, by_uid, block_ts, latest, now)
        if last_ok >= head_from:
            scan_state['last'] = latest if ok else last_ok

    # 2. Progressive backward backfill toward 24h (bounded chunks per tick to keep RPC gentle and UI responsive).
    earliest = scan_state.get('earliest') or 0
    if earliest > target_earliest:
        new_trades = []
        for _ in range(SETTLE_BACKFILL_CHUNKS):
            if earliest <= target_earliest:
                break
            c_to = earliest - 1
            c_frm = max(target_earliest, c_to - SETTLE_CHUNK + 1)
            try:
                logs = _settlement_logs(rpc, c_frm, c_to, [[TRADE_TOPIC, SETTLE_TOPIC]])
            except Exception:
                break
            _ingest_logs(logs, new_trades, seen, by_uid, block_ts)
            earliest = c_frm
        _finalize_new_trades(rpc, new_trades, settles, by_uid, block_ts, latest, now)
        scan_state['earliest'] = earliest

    # 3. Enrich signed limits (largest trades first), prune to 24h, sort chronologically, atomic write.
    _backfill_limits(settles)
    cutoff = now - SETTLE_MAX_AGE
    settles[:] = [t for t in settles if t.get('t', now) >= cutoff]
    settles.sort(key=lambda x: (x.get('t', 0), x.get('uid', '')))
    liveuids = {t['uid'] for t in settles}
    seen.intersection_update(liveuids)
    for u in [u for u in by_uid if u not in liveuids]:
        del by_uid[u]
    live = {t['blk'] for t in settles if 'blk' in t}
    for k in [k for k in block_ts if k not in live]:
        del block_ts[k]
    sname = lambda t: solver_names.get((t.get('solverAddr') or '').lower()) if t.get('solverAddr') else None
    backfilling = (scan_state.get('earliest') or latest) > target_earliest
    body = json.dumps({
        'as_of': now, 'pair': 'ETH/USD', 'source': 'CoW GPv2 settlements',
        'window_ms': SETTLE_MAX_AGE,
        'from_block': scan_state.get('earliest') or None,
        'to_block': scan_state.get('last') or None,
        'backfilling': backfilling,
        'trades': [{'t': t['t'], 'side': t['side'], 'exec': t['exec'],
                    'limit': t.get('limit'), 'vol': t['vol'], 'quote': t['quote'],
                    'uid': t['uid'], 'solver': sname(t), 'solverAddr': t.get('solverAddr'),
                    **({'blk': t['blk']} if t.get('blk') else {})}
                   for t in settles if 't' in t],
    }, separators=(',', ':')).encode()
    _atomic_write(settle_out, body)
    return backfilling or any('limit' not in x for x in settles)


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
    lock = threading.Lock()
    cex = deque(maxlen=CEX_MAX)
    uni = deque(maxlen=UNI_MAX)
    last_block = [0]
    latest_seen_block = [0]
    dirty = [False]
    hist = {}
    settles = []           # [{t,side,exec,limit,vol,quote,uid,dec,solverAddr,blk}], kept 24h
    seen = set()           # order uids already captured
    by_uid = {}            # uid -> trade dict (so a re-scan can backfill the solver on reloaded trades)
    block_ts = {}          # block number -> ms
    scan_state = {'last': 0, 'earliest': 0}
    solver_names = {}      # solver address (lowercase) -> display name (from the CoW CMS)
    # Reload prior history so a restart never starts the chart blank.
    if out.exists():
        try:
            prior = json.loads(out.read_bytes())
            cex.extend(prior.get('cex', [])[-CEX_MAX:])
            uni.extend(prior.get('onchain', [])[-UNI_MAX:])
            last_block[0] = uni[-1]['block'] if uni else 0
            latest_seen_block[0] = last_block[0]
        except Exception:
            pass
    if hist_out.exists():
        try:
            hist = {k: v for k, v in json.loads(hist_out.read_bytes()).items() if k in HIST}
        except Exception:
            pass
    if settle_out.exists():
        try:
            prior_s = json.loads(settle_out.read_bytes())
            if isinstance(prior_s.get('from_block'), int) and prior_s['from_block'] > 0:
                scan_state['earliest'] = prior_s['from_block']
            if isinstance(prior_s.get('to_block'), int) and prior_s['to_block'] > 0:
                scan_state['last'] = prior_s['to_block']
            for t in prior_s.get('trades', []):
                if t.get('uid') and t['uid'] not in seen:
                    seen.add(t['uid'])
                    dec = 18 if t.get('quote') == 'DAI' else 6
                    d = {**t, 'dec': dec}; settles.append(d); by_uid[t['uid']] = d   # re-scan backfills solver
        except Exception:
            pass

    def write_settlements(now, latest):
        return step_settlements(rpc, now, latest, settles, seen, by_uid, block_ts, scan_state, solver_names, settle_out)

    def hist_worker():
        while True:
            try:
                fresh = _history()
                for k, v in fresh.items():
                    if v:
                        hist[k] = v  # keep last-good for any range Binance failed on
                if hist:
                    body = json.dumps({'as_of': int(time.time() * 1000), 'pair': 'ETH/USD',
                                       'source': 'Binance ETHUSDT klines', **hist},
                                      separators=(',', ':')).encode()
                    _atomic_write(hist_out, body)
            except Exception:
                pass
            time.sleep(HIST_EVERY)

    def uni_worker():
        while True:
            try:
                point, updated, seen_blk = _poll_uni_once(rpc, last_block[0])
                with lock:
                    if seen_blk and seen_blk > latest_seen_block[0]:
                        latest_seen_block[0] = seen_blk
                    if point is not None:
                        uni.append(point)
                        last_block[0] = updated
                        dirty[0] = True
            except Exception:
                pass
            time.sleep(UNI_POLL_EVERY)

    def settle_worker():
        last_solvers = 0.0
        while True:
            if time.time() - last_solvers >= SOLVERS_EVERY:
                try:
                    fresh = _cms_solvers()
                    if fresh:
                        solver_names.clear(); solver_names.update(fresh)
                except Exception:
                    pass
                last_solvers = time.time()
            catching_up = False
            try:
                with lock:
                    blk = latest_seen_block[0]
                if not blk:
                    blk, _, _ = _latest_block(rpc)
                if blk:
                    catching_up = bool(write_settlements(int(time.time() * 1000), blk))
            except Exception:
                pass
            time.sleep(SETTLE_BACKFILL_EVERY if catching_up else SETTLE_EVERY)

    threading.Thread(target=hist_worker, name='price-hist', daemon=True).start()
    if rpc:
        threading.Thread(target=uni_worker, name='price-uni', daemon=True).start()
        threading.Thread(target=settle_worker, name='price-settle', daemon=True).start()

    print(f'price feed -> {out}  interval={args.interval}s', flush=True)
    cex_pool = ThreadPoolExecutor(max_workers=3)
    try:
        next_tick = time.monotonic()
        while True:
            now = int(time.time() * 1000)
            try:
                price, sources = _cex_median(cex_pool)
            except Exception:
                price, sources = None, 0
            should_write = False
            with lock:
                if price is not None:
                    cex.append({'t': now, 'p': round(price, 4), 'n': sources})
                    dirty[0] = True
                cutoff = now - WINDOW_MS
                _trim_window(cex, cutoff)
                _trim_window(uni, cutoff)
                if dirty[0] or not out.exists():
                    cex_list = list(cex)
                    uni_list = list(uni)
                    dirty[0] = False
                    should_write = True
            if should_write:
                latest = {'cex': cex_list[-1]['p'] if cex_list else None,
                          'onchain': uni_list[-1]['p'] if uni_list else None, 't': now}
                body = json.dumps({'as_of': now, 'pair': 'ETH/USD',
                                   'sources': {'cex': 'median(Binance,Coinbase,Kraken)',
                                               'onchain': 'Uniswap v3 USDC/WETH 0.05%'},
                                   'cex': cex_list, 'onchain': uni_list, 'latest': latest},
                                  separators=(',', ':')).encode()
                _atomic_write(out, body)
            next_tick += args.interval
            sleep_for = next_tick - time.monotonic()
            if sleep_for < 0:
                next_tick = time.monotonic()
                sleep_for = 0.05
            time.sleep(sleep_for)
    finally:
        cex_pool.shutdown(wait=False)


if __name__ == '__main__':
    main()
