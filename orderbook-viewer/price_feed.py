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
import urllib.parse
import urllib.request
import uuid

import networks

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

# CoW settlements (GPv2) for supported mainnet tokens/stable, over a rolling 24h window.
SETTLEMENT = '0x9008D19f58AAbD9eD0D60971565AA8510560ab41'   # same address on every CoW chain
# CoW FlashLoanRouter (same CREATE2 address across chains); emits Settlement(realSolver) before GPv2Settlement.
FLASHLOAN_ROUTER = '0x9da8b48441583a2b93e2ef8213aad0ec0b392c69'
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
NATIVE_ETH = '0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee'
ETH_QUOTES = {WETH_ADDR: 'WETH', NATIVE_ETH: 'ETH'}
# Mainnet Ethereum tokens with live CEX feeds, historic Binance klines, and 24h CoW GPv2 settlements.
# CEX prices for all tokens are fetched in 3 single-request batch calls (Binance + Coinbase + Kraken),
# and all GPv2 settlements come from the single existing eth_getLogs scan (zero extra RPC calls).
TOKENS = [
    {'id': 'eth', 'symbol': 'ETH', 'pair': 'ETH/USD', 'addr': WETH_ADDR, 'decimals': 18,
     'binance': 'ETHUSDT', 'coinbase': 'ETH', 'kraken': 'ETHUSD', 'kraken_key': 'XETHZUSD', 'uni_pool': UNI_POOL},
    {'id': 'wbtc', 'symbol': 'WBTC', 'pair': 'WBTC/USD', 'addr': '0x2260fac5e5542a773aa44fbcfedf7c193bc2c599', 'decimals': 8,
     'binance': 'BTCUSDT', 'coinbase': 'BTC', 'kraken': 'XBTUSD', 'kraken_key': 'XXBTZUSD'},
    {'id': 'cbbtc', 'symbol': 'cbBTC', 'pair': 'cbBTC/USD', 'addr': '0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf', 'decimals': 8,
     'binance': 'BTCUSDT', 'coinbase': 'BTC', 'kraken': 'XBTUSD', 'kraken_key': 'XXBTZUSD'},
    {'id': 'link', 'symbol': 'LINK', 'pair': 'LINK/USD', 'addr': '0x514910771af9ca656af840dff83e8264ecf986ca', 'decimals': 18,
     'binance': 'LINKUSDT', 'coinbase': 'LINK', 'kraken': 'LINKUSD', 'kraken_key': 'LINKUSD'},
    {'id': 'aave', 'symbol': 'AAVE', 'pair': 'AAVE/USD', 'addr': '0x7fc66500c84a76ad7e9c93437bfc5ac33e2ddae9', 'decimals': 18,
     'binance': 'AAVEUSDT', 'coinbase': 'AAVE', 'kraken': 'AAVEUSD', 'kraken_key': 'AAVEUSD'},
    {'id': 'cow', 'symbol': 'COW', 'pair': 'COW/USD', 'addr': '0xdef1ca1fb7fbcdc777520aa7f396b4e015f497ab', 'decimals': 18,
     'binance': 'COWUSDT', 'coinbase': 'COW', 'kraken': 'COWUSD', 'kraken_key': 'COWUSD'},
    {'id': 'uni', 'symbol': 'UNI', 'pair': 'UNI/USD', 'addr': '0x1f9840a85d5af5bf1d1762f925bdaddc4201f984', 'decimals': 18,
     'binance': 'UNIUSDT', 'coinbase': 'UNI', 'kraken': 'UNIUSD', 'kraken_key': 'UNIUSD'},
    {'id': 'ldo', 'symbol': 'LDO', 'pair': 'LDO/USD', 'addr': '0x5a98fcbea516cf06857215779fd812ca3bef1b32', 'decimals': 18,
     'binance': 'LDOUSDT', 'coinbase': 'LDO', 'kraken': 'LDOUSD', 'kraken_key': 'LDOUSD'},
    {'id': 'paxg', 'symbol': 'PAXG', 'pair': 'PAXG/USD', 'addr': '0x45804880de22913dafe09f4980848ece6ecbaf78', 'decimals': 18,
     'binance': 'PAXGUSDT', 'coinbase': 'PAXG', 'kraken': None, 'kraken_key': None},
]
TOKEN_BY_ID = {t['id']: t for t in TOKENS}
# Map both WETH and native ETH (0xeeee...) to 'eth' so GPv2 native-ETH buys are captured.
TOKEN_BY_ADDR = {t['addr'].lower(): t for t in TOKENS}
TOKEN_BY_ADDR[NATIVE_ETH] = TOKEN_BY_ID['eth']
# Additional CEX/historic price feeds shared by non-mainnet networks (ride inside the same 3 batch CEX calls).
EXTRA_FEED_TOKENS = [
    {'id': 'arb', 'symbol': 'ARB', 'pair': 'ARB/USD',
     'binance': 'ARBUSDT', 'coinbase': 'ARB', 'kraken': 'ARBUSD', 'kraken_key': 'ARBUSD'},
    {'id': 'gno', 'symbol': 'GNO', 'pair': 'GNO/USD',
     'binance': 'GNOUSDT', 'coinbase': 'GNO', 'kraken': 'GNOUSD', 'kraken_key': 'GNOUSD'},
]
PRICE_TOKENS = TOKENS + EXTRA_FEED_TOKENS
# Mainnet USD stables (aligned with config/mainnet/catalog.json + major USD stables).
STABLES = {
    '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48': ('USDC', 6),
    '0xdac17f958d2ee523a2206206994597c13d831ec7': ('USDT', 6),
    '0x6b175474e89094c44da98b954eedeac495271d0f': ('DAI', 18),
    '0xdc035d45d973e3ec169d2276ddab16f1e407384f': ('USDS', 18),
    '0x4c9edd5852cd905f086c759e8383e09bff1e68b3': ('USDe', 18),
    '0x6c3ea9036406852006290770bedfcaba0e23a0e8': ('PYUSD', 6),
    '0x40d16fc0246ad3160ccc09b8d0d3a2cd28ae6c2f': ('GHO', 18),
    '0x8292bb45bf1ee4d140127049757c2e0ff06317ed': ('RLUSD', 18),
    '0x5f98805a4e8be255a32880fdec7f6728c6568ba0': ('LUSD', 18),
    '0x853d955acef822db058eb8505911ed77f175b99e': ('FRAX', 18),
    '0xcacd6fd266af91b8aed52accc382b4e165586e29': ('frxUSD', 18),
    '0xf939e0a03fb07f59a73314e73794be0e57ac1b4e': ('crvUSD', 18),
    '0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d': ('USD1', 18),
}
# Additional live CoW settlement networks sharing the canonical CEX/historic price feeds.
L2_CHAINS = {
    'base': {
        'chain_id': 8453, 'api_slug': 'base', 'block_ms': 200,
        'chunk': 40_000, 'lookback_fast': 18_000, 'lookback_24h': 432_000, 'backfill_chunks': 4,
        'eth_quotes': {'0x4200000000000000000000000000000000000006': 'WETH', NATIVE_ETH: 'ETH'},
        'stables': {
            '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913': ('USDC', 6),
            '0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca': ('USDbC', 6),
            '0x50c5725949a6f0c72e6c4a641f24049a917db0cb': ('DAI', 18),
            '0x820c137fa70c8691f0e44dc420a5e53c168921dc': ('USDS', 18),
            '0xfde4c96c8593536e31f229ea8f37b2ada2699bb2': ('USDT', 6),
        },
        'tokens': [
            {'id': 'eth', 'feed': 'eth', 'pair': 'ETH/USD', 'decimals': 18,
             'addrs': ['0x4200000000000000000000000000000000000006', NATIVE_ETH]},
            {'id': 'cbbtc', 'feed': 'cbbtc', 'pair': 'cbBTC/USD', 'decimals': 8,
             'addrs': ['0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf']},
            {'id': 'wbtc', 'feed': 'wbtc', 'pair': 'WBTC/USD', 'decimals': 8,
             'addrs': ['0x0555e30da8f98308edb960aa94c0db47230d2b9c']},
            {'id': 'aave', 'feed': 'aave', 'pair': 'AAVE/USD', 'decimals': 18,
             'addrs': ['0x63706e401c06ac8513145b7687a14804d17f814b']},
            {'id': 'link', 'feed': 'link', 'pair': 'LINK/USD', 'decimals': 18,
             'addrs': ['0x88fb150bdc53a65fe94dea0c9ba0a6daf8c6e196']},
            {'id': 'cow', 'feed': 'cow', 'pair': 'COW/USD', 'decimals': 18,
             'addrs': ['0xc694a91e6b071bf030a18bd3053a7fe09b6dae69']},
            {'id': 'uni', 'feed': 'uni', 'pair': 'UNI/USD', 'decimals': 18,
             'addrs': ['0xc3de830ea07524a0761646a6a4e4be0e114a3c83']},
        ],
    },
    'arbitrum': {
        'chain_id': 42161, 'api_slug': 'arbitrum_one', 'block_ms': 280,
        'chunk': 40_000, 'lookback_fast': 13_000, 'lookback_24h': 310_000, 'backfill_chunks': 4,
        'eth_quotes': {'0x82af49447d8a07e3bd95bd0d56f35241523fbab1': 'WETH', NATIVE_ETH: 'ETH'},
        'stables': {
            '0xaf88d065e77c8cc2239327c5edb3a432268e5831': ('USDC', 6),
            '0xff970a61a04b1ca14834a43f5de4533ebddb5cc8': ('USDC.e', 6),
            '0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9': ('USD₮0', 6),
            '0xda10009cbd5d07dd0cecc66161fc93d7c9000da1': ('DAI', 18),
        },
        'tokens': [
            {'id': 'eth', 'feed': 'eth', 'pair': 'ETH/USD', 'decimals': 18,
             'addrs': ['0x82af49447d8a07e3bd95bd0d56f35241523fbab1', NATIVE_ETH]},
            {'id': 'wbtc', 'feed': 'wbtc', 'pair': 'WBTC/USD', 'decimals': 8,
             'addrs': ['0x2f2a2543b76a4166549f7aab2e75bef0aefc5b0f']},
            {'id': 'cbbtc', 'feed': 'cbbtc', 'pair': 'cbBTC/USD', 'decimals': 8,
             'addrs': ['0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf']},
            {'id': 'arb', 'feed': 'arb', 'pair': 'ARB/USD', 'decimals': 18,
             'addrs': ['0x912ce59144191c1204e64559fe8253a0e49e6548']},
            {'id': 'link', 'feed': 'link', 'pair': 'LINK/USD', 'decimals': 18,
             'addrs': ['0xf97f4df75117a78c1a5a0dbb814af92458539fb4']},
            {'id': 'aave', 'feed': 'aave', 'pair': 'AAVE/USD', 'decimals': 18,
             'addrs': ['0xba5ddd1f9d7f570dc94a51479a000e3bce967196']},
            {'id': 'uni', 'feed': 'uni', 'pair': 'UNI/USD', 'decimals': 18,
             'addrs': ['0xfa7f8980b0f1e64a2062791cc3b0871572f1f7f0']},
            {'id': 'cow', 'feed': 'cow', 'pair': 'COW/USD', 'decimals': 18,
             'addrs': ['0xcb8b5cd20bdcaea9a010ac1f8d835824f5c87a04']},
        ],
    },
    'gnosis': {
        'chain_id': 100, 'api_slug': 'xdai', 'block_ms': 5100,
        'chunk': 4_000, 'lookback_fast': 720, 'lookback_24h': 17_280, 'backfill_chunks': 4,
        'eth_quotes': {'0x6a023ccd1ff6f2045c3309768ead9e68f978f6e1': 'WETH'},
        'stables': {
            '0x2a22f9c3b484c3629090feed35f17ff8f88f76f0': ('USDC.e', 6),
            '0xddafbb505ad214d7b80b1f830fccc89b60fb7a83': ('USDC', 6),
            '0xe91d153e0b41518a2ce8dd3d7944fa863463a97d': ('WXDAI', 18),
            NATIVE_ETH: ('xDAI', 18),
            '0x4ecaba5870353805a9f068101a40e0f32ed605c6': ('USDT', 6),
        },
        'tokens': [
            {'id': 'gno', 'feed': 'gno', 'pair': 'GNO/USD', 'decimals': 18,
             'addrs': ['0x9c58bacc331c9aa871afd802db6379a98e80cedb']},
            {'id': 'weth', 'feed': 'eth', 'pair': 'WETH/USD', 'decimals': 18,
             'addrs': ['0x6a023ccd1ff6f2045c3309768ead9e68f978f6e1']},
            {'id': 'wbtc', 'feed': 'wbtc', 'pair': 'WBTC/USD', 'decimals': 8,
             'addrs': ['0x8e5bbbb09ed1ebde8674cda39a0c169401db4252']},
            {'id': 'cow', 'feed': 'cow', 'pair': 'COW/USD', 'decimals': 18,
             'addrs': ['0x177127622c4a00f3d409b75571e12cb3c8973d3c']},
            {'id': 'aave', 'feed': 'aave', 'pair': 'AAVE/USD', 'decimals': 18,
             'addrs': ['0xdf613af6b44a31299e48131e9347f034347e2f00']},
        ],
    },
}
for _cfg in L2_CHAINS.values():
    _cfg['token_by_addr'] = {a.lower(): t for t in _cfg['tokens'] for a in t['addrs']}
QUOTE_DEC_BY_SYM = {sym: dec for sym, dec in STABLES.values()}
for _cfg in L2_CHAINS.values():
    for _sym, _dec in _cfg['stables'].values():
        QUOTE_DEC_BY_SYM[_sym] = _dec
QUOTE_DEC_BY_SYM.update({'ETH': 18, 'WETH': 18})
SETTLE_SCHEMA = 3                # bump triggers one-time 24h rescan when coverage/solver parsing expands
SETTLE_EVERY = 15.0              # steady-state scan for new settlements every ~15s
SETTLE_BACKFILL_EVERY = 2.0      # shorter cadence while backfilling older 24h history
SETTLE_LOOKBACK_FAST = 320       # blocks (~1h) scanned immediately on first run
SETTLE_LOOKBACK_24H = 7200       # blocks (~24h at 12s/block) for full 24h fill view
SETTLE_LOOKBACK = SETTLE_LOOKBACK_24H
SETTLE_CHUNK = 120               # eth_getLogs block window per request
SETTLE_BACKFILL_CHUNKS = 8       # backward chunks (~960 blocks ≈ 3.2h) per backfill tick
SETTLE_MAX_AGE = 24 * 3600_000   # keep 24h of settlements (ms)
SETTLE_LIMIT_BATCH = 40          # signed-limit lookups per tick (largest volume first)


def _round_price(p):
    if p is None:
        return None
    a = abs(p)
    if a >= 100:
        return round(p, 4)
    if a >= 1:
        return round(p, 5)
    if a >= 0.01:
        return round(p, 6)
    return round(p, 8)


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


def _binance_batch(symbols):
    q = urllib.parse.quote(json.dumps(sorted(set(symbols)), separators=(',', ':')))
    rows = _get(f'https://api.binance.com/api/v3/ticker/price?symbols={q}', timeout=4.0)
    return {r['symbol']: float(r['price']) for r in rows if r.get('symbol') and float(r.get('price', 0)) > 0}


def _coinbase_batch(symbols):
    rates = (_get('https://api.coinbase.com/v2/exchange-rates?currency=USD', timeout=4.0).get('data') or {}).get('rates') or {}
    out = {}
    for sym in set(symbols):
        raw = rates.get(sym)
        if raw:
            val = float(raw)
            if val > 0:
                out[sym] = 1.0 / val
    return out


def _kraken_batch(pairs):
    pair_list = sorted({p for p in pairs if p})
    if not pair_list:
        return {}
    res = _get('https://api.kraken.com/0/public/Ticker?pair=' + ','.join(pair_list), timeout=4.0).get('result') or {}
    return {k: float(v['c'][0]) for k, v in res.items() if isinstance(v, dict) and v.get('c') and float(v['c'][0]) > 0}


def _cex_medians_batch(pool=None, tokens=None):
    """Fetch CEX medians for all configured tokens in 3 parallel batch HTTP calls (1 per exchange)."""
    tokens = tokens or PRICE_TOKENS
    bn_syms = [t['binance'] for t in tokens if t.get('binance')]
    cb_syms = [t['coinbase'] for t in tokens if t.get('coinbase')]
    kr_pairs = [t['kraken'] for t in tokens if t.get('kraken')]
    sources = {'binance': {}, 'coinbase': {}, 'kraken': {}}
    tasks = [('binance', _binance_batch, bn_syms), ('coinbase', _coinbase_batch, cb_syms), ('kraken', _kraken_batch, kr_pairs)]
    if pool is not None:
        futs = {pool.submit(fn, arg): name for name, fn, arg in tasks}
        try:
            for fut in as_completed(futs, timeout=4.5):
                name = futs[fut]
                try:
                    sources[name] = fut.result() or {}
                except Exception:
                    pass
        except TimeoutError:
            pass
    else:
        for name, fn, arg in tasks:
            try:
                sources[name] = fn(arg) or {}
            except Exception:
                pass
    out = {}
    for t in tokens:
        vals = []
        p_bn = sources['binance'].get(t.get('binance'))
        if p_bn and p_bn > 0:
            vals.append(p_bn)
        p_cb = sources['coinbase'].get(t.get('coinbase'))
        if p_cb and p_cb > 0:
            vals.append(p_cb)
        kr_key = t.get('kraken_key') or t.get('kraken')
        p_kr = sources['kraken'].get(kr_key) or sources['kraken'].get(t.get('kraken'))
        if p_kr and p_kr > 0:
            vals.append(p_kr)
        med = _median(vals)
        if med is not None:
            out[t['id']] = (_round_price(med), len(vals))
    return out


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


def _klines(interval, limit, symbol='ETHUSDT'):
    rows = _get(f'https://api.binance.com/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}', timeout=8)
    # each row: [openTime, open, high, low, close, ..., closeTime, ...] -> [closeTime(ms), close]
    # Stamp each candle's close price at its closeTime (clamped to now for the live open candle)
    # instead of openTime, which shifts 5m/1h/4h history early by one full bar.
    now_ms = int(time.time() * 1000)
    return [[min(now_ms, int(r[6]) + 1) if len(r) > 6 else int(r[0]), _round_price(float(r[4]))] for r in rows]


def _history(symbol='ETHUSDT'):
    out = {}
    for key, (interval, limit) in HIST.items():
        try:
            out[key] = _klines(interval, limit, symbol=symbol)
        except Exception:
            pass
    return out


def _settlement_logs(url, frm, to, topics=None):
    return _rpc_call(url, 'eth_getLogs', [{
        'address': [SETTLEMENT, FLASHLOAN_ROUTER],
        'topics': topics or [TRADE_TOPIC],
        'fromBlock': hex(frm),
        'toBlock': hex(to),
    }], timeout=15) or []


def _cms_solvers_by_chain():
    """CoW CMS -> {chain_id: {solver address (lowercase) -> display name}} across all networks."""
    out = {}
    for it in (_get(CMS_SOLVERS_URL, timeout=12).get('data') or []):
        a = it.get('attributes', it)
        name = a.get('displayName')
        nets = a.get('solver_networks') or {}
        for n in (nets.get('data') if isinstance(nets, dict) else nets) or []:
            na = n.get('attributes', n)
            net = na.get('network') or {}
            net = (net.get('data') or {}).get('attributes', net) if isinstance(net, dict) else {}
            cid = net.get('chainId')
            if name and na.get('address') and isinstance(cid, int):
                out.setdefault(cid, {})[na['address'].lower()] = name
    return out


def _cms_solvers():
    """CoW CMS -> {solver address (lowercase) -> display name} for mainnet."""
    return _cms_solvers_by_chain().get(1, {})


def _block_time_ms(url, blk):
    res = _rpc_call(url, 'eth_getBlockByNumber', [hex(blk), False], timeout=8) or {}
    return int(res.get('timestamp', '0x0'), 16) * 1000


def _decode_trade(lg, token_by_addr=TOKEN_BY_ADDR, stables=STABLES, eth_quotes=ETH_QUOTES):
    """GPv2 Trade log -> a supported token/stable or non-ETH token/(W)ETH settlement, or None."""
    d = lg['data'][2:]
    w = lambda i: d[i * 64:(i + 1) * 64]
    sell = '0x' + w(0)[-40:]
    buy = '0x' + w(1)[-40:]
    sell_amt, buy_amt = int(w(2), 16), int(w(3), 16)
    if not (sell_amt > 0 and buy_amt > 0):
        return None
    off = int(w(5), 16) * 2                      # byte offset of the orderUid bytes (chars)
    ulen = int(d[off:off + 64], 16)
    uid = '0x' + d[off + 64:off + 64 + ulen * 2]
    s, b = sell.lower(), buy.lower()
    blk = int(lg['blockNumber'], 16)
    # 1. Supported token (including native ETH buys on ETH-native chains) <-> USD stablecoin
    if s in token_by_addr and b in stables:
        tok = token_by_addr[s]; sym, dec = stables[b]; bdec = tok['decimals']
        vol = buy_amt / 10 ** dec; px = vol / (sell_amt / 10 ** bdec); side = 'sell'
        if not (px > 0 and vol >= 1):
            return None
        return {'token': tok['id'], 'blk': blk, 'side': side, 'exec': _round_price(px),
                'vol': round(vol), 'quote': sym, 'dec': dec, 'bdec': bdec, 'uid': uid}
    if b in token_by_addr and s in stables:
        tok = token_by_addr[b]; sym, dec = stables[s]; bdec = tok['decimals']
        vol = sell_amt / 10 ** dec; px = vol / (buy_amt / 10 ** bdec); side = 'buy'
        if not (px > 0 and vol >= 1):
            return None
        return {'token': tok['id'], 'blk': blk, 'side': side, 'exec': _round_price(px),
                'vol': round(vol), 'quote': sym, 'dec': dec, 'bdec': bdec, 'uid': uid}
    # 2. Non-ETH supported token <-> ETH/WETH (converted to USD at the trade's timestamp in _finalize_new_trades)
    if s in token_by_addr and token_by_addr[s].get('feed', token_by_addr[s]['id']) != 'eth' and b in eth_quotes:
        tok = token_by_addr[s]; bdec = tok['decimals']
        vol_eth = buy_amt / 1e18; px_eth = vol_eth / (sell_amt / 10 ** bdec)
        if not (px_eth > 0 and vol_eth > 0):
            return None
        return {'token': tok['id'], 'blk': blk, 'side': 'sell', 'exec_eth': px_eth, 'vol_eth': vol_eth,
                'quote': eth_quotes[b], 'dec': 18, 'bdec': bdec, 'uid': uid}
    if b in token_by_addr and token_by_addr[b].get('feed', token_by_addr[b]['id']) != 'eth' and s in eth_quotes:
        tok = token_by_addr[b]; bdec = tok['decimals']
        vol_eth = sell_amt / 1e18; px_eth = vol_eth / (buy_amt / 10 ** bdec)
        if not (px_eth > 0 and vol_eth > 0):
            return None
        return {'token': tok['id'], 'blk': blk, 'side': 'buy', 'exec_eth': px_eth, 'vol_eth': vol_eth,
                'quote': eth_quotes[s], 'dec': 18, 'bdec': bdec, 'uid': uid}
    return None


def _eth_usd_at(t_ms, cex_pts, d1_rows):
    """Best ETH/USD price at timestamp t_ms: live 1s CEX within 2m -> interpolated 5m klines within 15m -> nearest."""
    if cex_pts:
        best = min(cex_pts, key=lambda d: abs(d['t'] - t_ms))
        if abs(best['t'] - t_ms) <= 120_000 and best.get('p', 0) > 0:
            return float(best['p'])
    if d1_rows:
        prev = None
        for r in d1_rows:
            if r[0] == t_ms and r[1] > 0:
                return float(r[1])
            if r[0] > t_ms:
                if prev and (r[0] - prev[0]) <= 15 * 60_000 and prev[1] > 0 and r[1] > 0:
                    frac = (t_ms - prev[0]) / (r[0] - prev[0])
                    return float(prev[1] + (r[1] - prev[1]) * frac)
                break
            prev = r
        best = min(d1_rows, key=lambda r: abs(r[0] - t_ms))
        if best[1] > 0:
            return float(best[1])
    if cex_pts and cex_pts[-1].get('p', 0) > 0:
        return float(cex_pts[-1]['p'])
    return None


def _parse_partner_fee(full_app_data):
    """Extract (volume_bps, app_code) from CoW order fullAppData JSON. Returns (0, None) on missing/invalid data."""
    if not full_app_data:
        return 0, None
    try:
        ad = json.loads(full_app_data) if isinstance(full_app_data, str) else full_app_data
    except Exception:
        return 0, None
    if not isinstance(ad, dict):
        return 0, None
    app = ad.get('appCode')
    app = str(app).strip()[:48] if isinstance(app, str) and app.strip() else None
    pf = (ad.get('metadata') or {}).get('partnerFee')
    bps = 0
    if isinstance(pf, dict):
        bps = int(pf.get('volumeBps') or pf.get('bps') or 0)
    elif isinstance(pf, list):
        for item in pf:
            if isinstance(item, dict):
                bps += int(item.get('volumeBps') or item.get('bps') or 0)
    if not (0 < bps < 5000):
        bps = 0
    return bps, app


def _order_info(uid, side, dec, base_dec=18, quote_usd=1.0, api_slug='mainnet'):
    """Fetch signed limit price (USD/base), partner volumeBps fee, and appCode in one CoW order API call."""
    try:
        o = _get(f'https://api.cow.fi/{api_slug}/api/v1/orders/' + uid, timeout=8)
        sa, ba = int(o['sellAmount']), int(o['buyAmount'])
        if side == 'sell':      # sold base -> min quote/base willing to accept
            lim = _round_price(((ba / 10 ** dec) / (sa / 10 ** base_dec)) * quote_usd)
        else:
            lim = _round_price(((sa / 10 ** dec) / (ba / 10 ** base_dec)) * quote_usd)   # bought base -> max quote/base
        pf_bps, app = _parse_partner_fee(o.get('fullAppData'))
        return lim, pf_bps, app
    except Exception:
        return None, 0, None


def _order_limit(uid, side, dec, base_dec=18, quote_usd=1.0, api_slug='mainnet'):
    """Signed limit price (USD per base token) for an order, from the orderbook API; None on failure."""
    return _order_info(uid, side, dec, base_dec, quote_usd, api_slug)[0]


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


def _scan_settlement_chunks(rpc, frm, to, settles, seen, by_uid, block_ts, latest_blk, latest_ts_ms, eth_usd_fn=None, *, chunk_size=SETTLE_CHUNK, block_ms=12_000, decode_fn=_decode_trade):
    """Scan [frm, to] forward in chunk_size slices. Returns (ok, last_completed_blk)."""
    blk, last_ok = frm, frm - 1
    new_trades = []
    while blk <= to:
        c_to = min(blk + chunk_size - 1, to)
        try:
            logs = _settlement_logs(rpc, blk, c_to, [[TRADE_TOPIC, SETTLE_TOPIC]])
        except Exception:
            _finalize_new_trades(rpc, new_trades, settles, seen, by_uid, block_ts, latest_blk, latest_ts_ms, eth_usd_fn, block_ms=block_ms)
            return False, last_ok
        _ingest_logs(logs, new_trades, seen, by_uid, block_ts, decode_fn=decode_fn)
        last_ok = c_to
        blk = c_to + 1
    _finalize_new_trades(rpc, new_trades, settles, seen, by_uid, block_ts, latest_blk, latest_ts_ms, eth_usd_fn, block_ms=block_ms)
    return True, last_ok


def _ingest_logs(logs, new_trades, seen, by_uid, block_ts, decode_fn=_decode_trade):
    solver_of = {}
    for lg in logs:
        if lg.get('topics') and lg['topics'][0] == SETTLE_TOPIC:
            txh = lg['transactionHash']
            addr = '0x' + lg['topics'][1][-40:].lower()
            # FlashLoanRouter emits Settlement(realSolver) alongside GPv2Settlement's
            # Settlement(FLASHLOAN_ROUTER) — always prefer the real solver over the router.
            if txh not in solver_of or (solver_of[txh] == FLASHLOAN_ROUTER and addr != FLASHLOAN_ROUTER):
                solver_of[txh] = addr
    for lg in logs:
        if not lg.get('topics') or lg['topics'][0] != TRADE_TOPIC:
            continue
        if lg.get('address') and lg['address'].lower() != SETTLEMENT.lower():
            continue
        t = decode_fn(lg)
        if not t:
            continue
        if lg.get('blockTimestamp') and t['blk'] not in block_ts:
            try:
                ts_ms = int(lg['blockTimestamp'], 16) * 1000
                if ts_ms > 0:
                    block_ts[t['blk']] = ts_ms
            except Exception:
                pass
        if t['uid'] in seen:                                  # reloaded/known -> backfill solver & blk only
            ex = by_uid.get(t['uid'])
            if ex:
                cand = solver_of.get(lg['transactionHash'])
                if cand and (not ex.get('solverAddr') or (ex.get('solverAddr') == FLASHLOAN_ROUTER and cand != FLASHLOAN_ROUTER)):
                    ex['solverAddr'] = cand
                if not ex.get('blk'):
                    ex['blk'] = t['blk']
            continue
        seen.add(t['uid'])
        t['solverAddr'] = solver_of.get(lg['transactionHash'])
        new_trades.append(t)


def _finalize_new_trades(rpc, new_trades, settles, seen, by_uid, block_ts, latest_blk, latest_ts_ms, eth_usd_fn=None, *, block_ms=12_000):
    if not new_trades:
        return
    missing_blks = sorted({t['blk'] for t in new_trades if t['blk'] not in block_ts})
    if missing_blks:
        with ThreadPoolExecutor(max_workers=min(6, len(missing_blks))) as pool:
            futs = {pool.submit(_block_time_ms, rpc, b): b for b in missing_blks}
            for fut, b in futs.items():
                try:
                    ts = fut.result()
                    block_ts[b] = ts if ts > 0 else latest_ts_ms - max(0, latest_blk - b) * block_ms
                except Exception:
                    block_ts[b] = latest_ts_ms - max(0, latest_blk - b) * block_ms
    for t in new_trades:
        t['t'] = block_ts[t['blk']]
        if 'exec_eth' in t:
            eth_px = eth_usd_fn(t['t']) if eth_usd_fn else None
            if not (eth_px and eth_px > 0):
                seen.discard(t['uid'])
                continue
            vol_usd = t['vol_eth'] * eth_px
            if vol_usd < 1:
                continue
            t['exec'] = _round_price(t['exec_eth'] * eth_px)
            t['vol'] = round(vol_usd)
            t['quote_usd'] = eth_px
            t.pop('exec_eth', None); t.pop('vol_eth', None)
        settles.append(t)
        by_uid[t['uid']] = t


def _backfill_limits(settles, batch=SETTLE_LIMIT_BATCH, api_slug='mainnet'):
    """Fetch signed limit prices and partner-fee metadata for unenriched trades, largest volume first."""
    missing = sorted([x for x in settles if 'limit' not in x or 'partner_bps' not in x], key=lambda x: -(x.get('vol') or 0))[:batch]
    if not missing:
        return
    with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
        if api_slug == 'mainnet':
            futs = {pool.submit(_order_info, t['uid'], t['side'], t.get('dec', 6), t.get('bdec', 18), t.get('quote_usd', 1.0)): t for t in missing}
        else:
            futs = {pool.submit(_order_info, t['uid'], t['side'], t.get('dec', 6), t.get('bdec', 18), t.get('quote_usd', 1.0), api_slug): t for t in missing}
        for fut, t in futs.items():
            try:
                res = fut.result()
                if isinstance(res, tuple):
                    lim, pf_bps, app = res
                else:
                    lim, pf_bps, app = res, 0, None
                if lim is not None or 'limit' not in t:
                    t['limit'] = lim
                t['partner_bps'] = pf_bps
                if pf_bps > 0 and app:
                    t['app'] = app
            except Exception:
                if 'limit' not in t:
                    t['limit'] = None
                t['partner_bps'] = 0


def step_settlements(rpc, now, latest, settles, seen, by_uid, block_ts, scan_state, solver_names, settle_out, eth_usd_fn=None, chain_cfg=None):
    """Advance live head scan + progressive 24h backward backfill across all supported tokens for a chain,
    enrich limits, prune to 24h, and write per-token JSON files (<out_dir>/<id>-settlements.json).
    Returns True while historical backfill or limit enrichment still has work pending (and made progress)."""
    tokens = chain_cfg['tokens'] if chain_cfg else TOKENS
    chunk_size = chain_cfg['chunk'] if chain_cfg else SETTLE_CHUNK
    lookback_fast = chain_cfg['lookback_fast'] if chain_cfg else SETTLE_LOOKBACK_FAST
    lookback_24h = chain_cfg['lookback_24h'] if chain_cfg else SETTLE_LOOKBACK_24H
    backfill_chunks = chain_cfg['backfill_chunks'] if chain_cfg else SETTLE_BACKFILL_CHUNKS
    block_ms = chain_cfg['block_ms'] if chain_cfg else 12_000
    api_slug = chain_cfg['api_slug'] if chain_cfg else 'mainnet'
    decode_fn = (lambda lg: _decode_trade(lg, chain_cfg['token_by_addr'], chain_cfg['stables'], chain_cfg['eth_quotes'])) if chain_cfg else _decode_trade
    target_earliest = max(1, latest - lookback_24h)
    made_progress = False
    # 1. Head scan: always capture the latest ~1h (or delta since last) immediately so live view never waits.
    if not scan_state.get('last'):
        head_from = max(target_earliest, latest - lookback_fast)
        ok, last_ok = _scan_settlement_chunks(rpc, head_from, latest, settles, seen, by_uid, block_ts, latest, now, eth_usd_fn, chunk_size=chunk_size, block_ms=block_ms, decode_fn=decode_fn)
        if last_ok >= head_from:
            scan_state['last'] = latest if ok else last_ok
            if not scan_state.get('earliest') or scan_state['earliest'] > head_from:
                scan_state['earliest'] = head_from
            made_progress = True
    elif latest > scan_state['last']:
        head_from = max(target_earliest, scan_state['last'] + 1)
        ok, last_ok = _scan_settlement_chunks(rpc, head_from, latest, settles, seen, by_uid, block_ts, latest, now, eth_usd_fn, chunk_size=chunk_size, block_ms=block_ms, decode_fn=decode_fn)
        if last_ok >= head_from:
            scan_state['last'] = latest if ok else last_ok
            made_progress = True

    # 2. Progressive backward backfill toward 24h (bounded chunks per tick to keep RPC gentle and UI responsive).
    earliest = scan_state.get('earliest') or 0
    if earliest > target_earliest:
        new_trades = []
        for _ in range(backfill_chunks):
            if earliest <= target_earliest:
                break
            c_to = earliest - 1
            c_frm = max(target_earliest, c_to - chunk_size + 1)
            try:
                logs = _settlement_logs(rpc, c_frm, c_to, [[TRADE_TOPIC, SETTLE_TOPIC]])
            except Exception:
                break
            _ingest_logs(logs, new_trades, seen, by_uid, block_ts, decode_fn=decode_fn)
            earliest = c_frm
            made_progress = True
        _finalize_new_trades(rpc, new_trades, settles, seen, by_uid, block_ts, latest, now, eth_usd_fn, block_ms=block_ms)
        scan_state['earliest'] = earliest

    # 3. Enrich signed limits & partner-fee metadata (largest trades first), prune to 24h, sort chronologically, atomic write per token.
    missing_before = sum(1 for x in settles if 'limit' not in x or 'partner_bps' not in x)
    _backfill_limits(settles, api_slug=api_slug)
    if missing_before > sum(1 for x in settles if 'limit' not in x or 'partner_bps' not in x):
        made_progress = True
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
    # Group trades by token id (legacy/untagged trades default to first configured token).
    default_tid = tokens[0]['id']
    by_token = {tok['id']: [] for tok in tokens}
    for t in settles:
        if 't' not in t:
            continue
        tid = t.get('token') or default_tid
        if tid in by_token:
            by_token[tid].append({
                't': t['t'], 'side': t['side'], 'exec': t['exec'],
                'limit': t.get('limit'), 'vol': t['vol'], 'quote': t['quote'],
                'uid': t['uid'], 'solver': sname(t), 'solverAddr': t.get('solverAddr'),
                **({'blk': t['blk']} if t.get('blk') else {}),
                **({'quoteUsd': t['quote_usd']} if t.get('quote_usd') else {}),
                **({'partnerBps': t['partner_bps']} if 'partner_bps' in t else {}),
                **({'app': t['app']} if t.get('partner_bps') and t.get('app') else {}),
            })
    out_dir = settle_out.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    for tok in tokens:
        tid = tok['id']
        path = settle_out if (not chain_cfg and tid == 'eth') else (out_dir / f'{tid}-settlements.json')
        body = json.dumps({
            'as_of': now, 'pair': tok['pair'], 'source': 'CoW GPv2 settlements',
            'settle_schema': SETTLE_SCHEMA,
            'window_ms': SETTLE_MAX_AGE,
            'from_block': scan_state.get('earliest') or None,
            'to_block': scan_state.get('last') or None,
            'backfilling': backfilling,
            'trades': by_token[tid],
        }, separators=(',', ':')).encode()
        _atomic_write(path, body)
    # Only stay on the fast 2s backfill cadence if work remains AND this tick made progress (backs off to 15s on RPC errors).
    return made_progress and (backfilling or any('limit' not in x or 'partner_bps' not in x for x in settles))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=1.0)
    args = parser.parse_args()
    rpc = os.environ.get('RPC_ETH', '')
    out_dir = args.public / 'price'
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / 'eth.json'
    settle_out = out_dir / 'eth-settlements.json'
    # Publish live-token manifest so the frontend discovers all supported networks & tokens dynamically.
    manifest = {
        'tokens': [t['id'] for t in TOKENS],
        'networks': {
            'mainnet': {t['id']: t['id'] for t in TOKENS},
            **{net: {t['id']: t['feed'] for t in cfg['tokens']} for net, cfg in L2_CHAINS.items()},
        },
        'specs': {t['id']: {'symbol': t['symbol'], 'pair': t['pair'], 'has_onchain': bool(t.get('uni_pool'))} for t in PRICE_TOKENS},
    }
    _atomic_write(out_dir / 'tokens.json', json.dumps(manifest, separators=(',', ':')).encode())

    lock = threading.Lock()
    cex_by_tok = {t['id']: deque(maxlen=CEX_MAX) for t in PRICE_TOKENS}
    uni = deque(maxlen=UNI_MAX)
    last_block = [0]
    latest_seen_block = [0]
    dirty_eth = [False]
    hist_by_bn = {}        # binance symbol -> {'d1': ..., 'd7': ..., 'd30': ...}
    settles = []           # [{token,t,side,exec,limit,vol,quote,uid,dec,bdec,solverAddr,blk}], kept 24h
    seen = set()           # order uids already captured
    by_uid = {}            # uid -> trade dict
    block_ts = {}          # block number -> ms
    scan_state = {'last': 0, 'earliest': 0}
    solvers_by_chain = {}  # chain_id -> {solver address (lowercase) -> display name}
    solvers_any = {}       # cross-chain fallback for solvers reusing their EOA across chains
    solver_names = {}      # mainnet solver map (chain 1 + cross-chain fallback)

    # Reload prior history so a restart never starts any token's chart blank.
    all_settle_files = all((out_dir / f'{t["id"]}-settlements.json').exists() for t in TOKENS)
    for tok in PRICE_TOKENS:
        tid = tok['id']
        p_file = out_dir / f'{tid}.json'
        if p_file.exists():
            try:
                prior = json.loads(p_file.read_bytes())
                cex_by_tok[tid].extend(prior.get('cex', [])[-CEX_MAX:])
                if tid == 'eth':
                    uni.extend(prior.get('onchain', [])[-UNI_MAX:])
                    last_block[0] = uni[-1]['block'] if uni else 0
                    latest_seen_block[0] = last_block[0]
            except Exception:
                pass
        h_file = out_dir / f'{tid}-hist.json'
        if h_file.exists() and tok['binance'] not in hist_by_bn:
            try:
                hist_by_bn[tok['binance']] = {k: v for k, v in json.loads(h_file.read_bytes()).items() if k in HIST}
            except Exception:
                pass
    for tok in TOKENS:
        tid = tok['id']
        s_file = out_dir / f'{tid}-settlements.json'
        if s_file.exists():
            try:
                prior_s = json.loads(s_file.read_bytes())
                if tid == 'eth' and all_settle_files and prior_s.get('settle_schema') == SETTLE_SCHEMA:
                    if isinstance(prior_s.get('from_block'), int) and prior_s['from_block'] > 0:
                        scan_state['earliest'] = prior_s['from_block']
                    if isinstance(prior_s.get('to_block'), int) and prior_s['to_block'] > 0:
                        scan_state['last'] = prior_s['to_block']
                for t in prior_s.get('trades', []):
                    if t.get('uid') and t['uid'] not in seen:
                        seen.add(t['uid'])
                        dec = QUOTE_DEC_BY_SYM.get(t.get('quote'), 18)
                        d = {**t, 'token': tid, 'dec': dec, 'bdec': tok['decimals']}
                        if t.get('quoteUsd'):
                            d['quote_usd'] = float(t['quoteUsd'])
                        if 'partnerBps' in t:
                            d['partner_bps'] = int(t['partnerBps'] or 0)
                        settles.append(d); by_uid[t['uid']] = d
            except Exception:
                pass

    eth_d1_retry = [0.0]

    def eth_usd_lookup(t_ms):
        with lock:
            cex_snap = list(cex_by_tok['eth'])
        d1 = (hist_by_bn.get('ETHUSDT') or {}).get('d1')
        if not d1 and time.time() - eth_d1_retry[0] >= 30.0:
            eth_d1_retry[0] = time.time()
            try:
                d1 = _klines('5m', 288, symbol='ETHUSDT')
                if d1:
                    hist_by_bn.setdefault('ETHUSDT', {})['d1'] = d1
            except Exception:
                d1 = None
        return _eth_usd_at(t_ms, cex_snap, d1)

    def write_settlements(now, latest):
        with lock:
            smap = dict(solver_names)
        return step_settlements(rpc, now, latest, settles, seen, by_uid, block_ts, scan_state, smap, settle_out, eth_usd_fn=eth_usd_lookup)

    def hist_worker():
        bn_syms = sorted({t['binance'] for t in PRICE_TOKENS if t.get('binance')})
        while True:
            try:
                with ThreadPoolExecutor(max_workers=4) as hpool:
                    futs = {hpool.submit(_history, sym): sym for sym in bn_syms}
                    for fut, sym in futs.items():
                        try:
                            fresh = fut.result() or {}
                            cur = hist_by_bn.setdefault(sym, {})
                            for k, v in fresh.items():
                                if v:
                                    cur[k] = v
                        except Exception:
                            pass
                now_ms = int(time.time() * 1000)
                for tok in PRICE_TOKENS:
                    h = hist_by_bn.get(tok['binance'])
                    if h:
                        body = json.dumps({'as_of': now_ms, 'pair': tok['pair'],
                                           'source': f"Binance {tok['binance']} klines", **h},
                                          separators=(',', ':')).encode()
                        _atomic_write(out_dir / f"{tok['id']}-hist.json", body)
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
                        dirty_eth[0] = True
            except Exception:
                pass
            time.sleep(UNI_POLL_EVERY)

    def refresh_solvers():
        try:
            fresh = _cms_solvers_by_chain()
            if fresh:
                merged_any = {}
                for cid in sorted(fresh):
                    merged_any.update(fresh[cid])
                if 1 in fresh:
                    merged_any.update(fresh[1])
                with lock:
                    solvers_any.clear(); solvers_any.update(merged_any)
                    for cid, smap in fresh.items():
                        solvers_by_chain.setdefault(cid, {}).clear()
                        solvers_by_chain[cid].update(smap)
                    solver_names.clear(); solver_names.update({**merged_any, **fresh.get(1, {})})
        except Exception:
            pass

    def settle_worker():
        last_solvers = time.time() if solvers_any else 0.0
        while True:
            if time.time() - last_solvers >= SOLVERS_EVERY:
                refresh_solvers()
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

    def l2_settle_worker():
        # Per-chain state for Base, Arbitrum, Gnosis settlements (reloads prior JSON on restart).
        chains = {}
        for net, cfg in L2_CHAINS.items():
            try:
                c_rpc = networks.rpc_url(net)
            except Exception:
                continue
            c_dir = out_dir / net
            c_dir.mkdir(parents=True, exist_ok=True)
            c_settles, c_seen, c_by_uid, c_bts = [], set(), {}, {}
            c_scan = {'last': 0, 'earliest': 0}
            all_present = all((c_dir / f"{t['id']}-settlements.json").exists() for t in cfg['tokens'])
            for idx, tok in enumerate(cfg['tokens']):
                sf = c_dir / f"{tok['id']}-settlements.json"
                if sf.exists():
                    try:
                        ps = json.loads(sf.read_bytes())
                        if idx == 0 and all_present and ps.get('settle_schema') == SETTLE_SCHEMA:
                            if isinstance(ps.get('from_block'), int) and ps['from_block'] > 0:
                                c_scan['earliest'] = ps['from_block']
                            if isinstance(ps.get('to_block'), int) and ps['to_block'] > 0:
                                c_scan['last'] = ps['to_block']
                        for t in ps.get('trades', []):
                            if t.get('uid') and t['uid'] not in c_seen:
                                c_seen.add(t['uid'])
                                dec = QUOTE_DEC_BY_SYM.get(t.get('quote'), 18)
                                d = {**t, 'token': tok['id'], 'dec': dec, 'bdec': tok['decimals']}
                                if t.get('quoteUsd'):
                                    d['quote_usd'] = float(t['quoteUsd'])
                                c_settles.append(d); c_by_uid[t['uid']] = d
                    except Exception:
                        pass
            if not c_settles:
                c_scan['last'] = 0; c_scan['earliest'] = 0
            chains[net] = (cfg, c_rpc, c_dir / f"{cfg['tokens'][0]['id']}-settlements.json", c_settles, c_seen, c_by_uid, c_bts, c_scan)
        if not chains:
            return
        last_solvers = time.time() if solvers_any else 0.0
        while True:
            if (not rpc or not solvers_any) and time.time() - last_solvers >= SOLVERS_EVERY:
                refresh_solvers()
                last_solvers = time.time()
            any_catching_up = False
            for net, (cfg, c_rpc, c_out, c_settles, c_seen, c_by_uid, c_bts, c_scan) in chains.items():
                try:
                    blk_hex = _rpc_call(c_rpc, 'eth_blockNumber', [], timeout=8)
                    blk = int(blk_hex, 16) if blk_hex else 0
                    if blk:
                        with lock:
                            smap = {**solvers_any, **solvers_by_chain.get(cfg['chain_id'], {})}
                        if step_settlements(c_rpc, int(time.time() * 1000), blk, c_settles, c_seen, c_by_uid, c_bts, c_scan, smap, c_out, eth_usd_fn=eth_usd_lookup, chain_cfg=cfg):
                            any_catching_up = True
                except Exception:
                    pass
            time.sleep(SETTLE_BACKFILL_EVERY if any_catching_up else SETTLE_EVERY)

    refresh_solvers()
    threading.Thread(target=hist_worker, name='price-hist', daemon=True).start()
    if rpc:
        threading.Thread(target=uni_worker, name='price-uni', daemon=True).start()
        threading.Thread(target=settle_worker, name='price-settle', daemon=True).start()
    threading.Thread(target=l2_settle_worker, name='price-settle-l2', daemon=True).start()

    print(f'price feed -> {out_dir} ({len(PRICE_TOKENS)} feeds, {1 + len(L2_CHAINS)} networks)  interval={args.interval}s', flush=True)
    cex_pool = ThreadPoolExecutor(max_workers=3)
    tick_n = 0
    try:
        next_tick = time.monotonic()
        while True:
            now = int(time.time() * 1000)
            tick_n += 1
            try:
                medians = _cex_medians_batch(cex_pool)
            except Exception:
                medians = {}
            cutoff = now - WINDOW_MS
            to_write = []
            with lock:
                for tok in PRICE_TOKENS:
                    tid = tok['id']
                    series = cex_by_tok[tid]
                    if tid in medians:
                        px, srcs = medians[tid]
                        series.append({'t': now, 'p': px, 'n': srcs})
                        if tid == 'eth':
                            dirty_eth[0] = True
                    _trim_window(series, cutoff)
                    if tid == 'eth':
                        _trim_window(uni, cutoff)
                        if dirty_eth[0] or not out.exists():
                            to_write.append((tok, list(series), list(uni)))
                            dirty_eth[0] = False
                    elif tick_n % 2 == 0 or not (out_dir / f'{tid}.json').exists():
                        to_write.append((tok, list(series), []))
            for tok, cex_list, uni_list in to_write:
                latest = {'cex': cex_list[-1]['p'] if cex_list else None,
                          'onchain': uni_list[-1]['p'] if uni_list else None, 't': now}
                sources_meta = {'cex': 'median(Binance,Coinbase,Kraken)' if tok.get('kraken') else 'median(Binance,Coinbase)'}
                if tok.get('uni_pool'):
                    sources_meta['onchain'] = 'Uniswap v3 USDC/WETH 0.05%'
                body = json.dumps({'as_of': now, 'pair': tok['pair'], 'sources': sources_meta,
                                   'cex': cex_list, 'onchain': uni_list, 'latest': latest},
                                  separators=(',', ':')).encode()
                _atomic_write(out_dir / f"{tok['id']}.json", body)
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
