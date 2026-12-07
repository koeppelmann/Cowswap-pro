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
    cex = deque(maxlen=CEX_MAX)
    uni = deque(maxlen=UNI_MAX)
    last_block = 0
    hist = {}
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
    last_write = 0.0
    last_hist = 0.0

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
        price, sources = _cex_median()
        if price is not None:
            cex.append({'t': now, 'p': round(price, 4), 'n': sources})
        # On-chain mid only on a new block (cheap; ~12s cadence).
        if rpc:
            try:
                block = _block(rpc)
                if block > last_block:
                    mid = _uni_mid(rpc)
                    if mid:
                        uni.append({'t': now, 'p': mid, 'block': block})
                    last_block = block
            except Exception:
                pass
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
