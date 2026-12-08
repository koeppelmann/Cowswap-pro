"""Unit tests for live price_feed.py: parallel CEX polling, block timestamps, retry on failed mid, 1h window trim, and settlement/CMS decoding."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import price_feed


class PriceFeedTests(unittest.TestCase):
    def test_cex_median_runs_in_parallel_and_tolerates_failing_source(self):
        def slow_a():
            time.sleep(0.15)
            return 2000.0

        def slow_b():
            time.sleep(0.15)
            return 2004.0

        def broken_c():
            raise RuntimeError('geo-blocked')

        with patch.object(price_feed, '_binance', slow_a), \
             patch.object(price_feed, '_coinbase', slow_b), \
             patch.object(price_feed, '_kraken', broken_c), \
             ThreadPoolExecutor(max_workers=3) as pool:
            t0 = time.monotonic()
            median, count = price_feed._cex_median(pool)
            elapsed = time.monotonic() - t0
        self.assertEqual(median, 2002.0)
        self.assertEqual(count, 2)
        self.assertLess(elapsed, 0.28)

    def test_poll_uni_once_uses_block_timestamp_and_does_not_skip_failed_block(self):
        block_ts = 1796000100 * 1000
        with patch.object(price_feed, '_latest_block', return_value=(100, block_ts, '0x' + 'aa' * 32)), \
             patch.object(price_feed, '_uni_mid', return_value=None):
            pt, blk, seen = price_feed._poll_uni_once('http://rpc.invalid', 99)
            self.assertIsNone(pt)
            self.assertEqual(blk, 99)  # must NOT advance last_block when _uni_mid failed
            self.assertEqual(seen, 100)

        with patch.object(price_feed, '_latest_block', return_value=(100, block_ts, '0x' + 'aa' * 32)), \
             patch.object(price_feed, '_uni_mid', return_value=1999.5):
            pt, blk, seen = price_feed._poll_uni_once('http://rpc.invalid', 99)
            self.assertEqual(pt, {'t': block_ts, 'p': 1999.5, 'block': 100})
            self.assertEqual(blk, 100)
            self.assertEqual(seen, 100)

    def test_trim_window_aligns_series_to_rolling_hour(self):
        now = 10_000_000
        series = deque([{'t': now - 4_000_000, 'p': 1}, {'t': now - 1_000_000, 'p': 2}, {'t': now, 'p': 3}])
        price_feed._trim_window(series, now - 3_600_000)
        self.assertEqual([d['p'] for d in series], [2, 3])

    def test_uni_mid_handles_empty_or_short_hex_safely(self):
        with patch.object(price_feed, '_rpc_call', return_value='0x'):
            self.assertIsNone(price_feed._uni_mid('http://rpc.invalid'))

    def test_decode_trade_and_cms_solvers_preserved(self):
        usdc = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        weth = price_feed.WETH_ADDR
        uid_bytes = bytes.fromhex('ab' * 56)
        w = lambda n: f'{n:064x}'
        wa = lambda a: a[2:].rjust(64, '0')
        # sell 2000 USDC -> buy 1 WETH (buy side)
        data = '0x' + wa(usdc) + wa(weth) + w(2000 * 10**6) + w(10**18) + w(0) + w(6 * 32) + w(len(uid_bytes)) + uid_bytes.hex()
        decoded = price_feed._decode_trade({'data': data, 'blockNumber': hex(20_000_000)})
        self.assertEqual(decoded['side'], 'buy')
        self.assertEqual(decoded['exec'], 2000.0)
        self.assertEqual(decoded['vol'], 2000)
        self.assertEqual(decoded['quote'], 'USDC')
        self.assertEqual(decoded['uid'], '0x' + uid_bytes.hex())

        cms_payload = {'data': [{
            'displayName': 'Rizzolver',
            'solver_networks': [{'address': '0xAbCd000000000000000000000000000000000001', 'network': {'chainId': 1}},
                                {'address': '0xAbCd000000000000000000000000000000000002', 'network': {'chainId': 100}}],
        }]}
        with patch.object(price_feed, '_get', return_value=cms_payload):
            solvers = price_feed._cms_solvers()
        self.assertEqual(solvers, {'0xabcd000000000000000000000000000000000001': 'Rizzolver'})

    def test_step_settlements_backfills_24h_retains_12h_and_prioritizes_large_limits(self):
        usdc = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        weth = price_feed.WETH_ADDR
        w = lambda n: f'{n:064x}'
        wa = lambda a: a[2:].rjust(64, '0')

        def make_trade_log(blk, vol_usdc, px, uid_byte, ts_sec=None):
            uid = bytes([uid_byte]) * 56
            eth_atoms = int(vol_usdc / px * 10**18)
            data = '0x' + wa(usdc) + wa(weth) + w(vol_usdc * 10**6) + w(eth_atoms) + w(0) + w(6 * 32) + w(len(uid)) + uid.hex()
            lg = {
                'topics': [price_feed.TRADE_TOPIC],
                'data': data,
                'blockNumber': hex(blk),
                'transactionHash': '0x' + f'{blk:064x}',
            }
            if ts_sec is not None:
                lg['blockTimestamp'] = hex(ts_sec)
            return lg

        latest = 20_010_000
        now_ms = 1_800_000_000_000
        blk_recent = latest - 10                         # ~2 min ago (has blockTimestamp)
        blk_12h = latest - 3600                          # ~12h ago (no blockTimestamp, fallback test)
        blk_26h = latest - 7800                          # >24h ago (should be pruned if present)

        all_logs = {
            blk_recent: [make_trade_log(blk_recent, 1000, 2000, 0x11, ts_sec=(now_ms - 120_000) // 1000)],
            blk_12h: [make_trade_log(blk_12h, 50_000, 1950, 0x22)],
        }

        def fake_logs(_rpc, frm, to, _topics=None):
            out = []
            for b, lgs in all_logs.items():
                if frm <= b <= to:
                    out.extend(lgs)
            return out

        limit_calls = []

        def fake_limit(uid, side, dec, base_dec=18, quote_usd=1.0):
            limit_calls.append(uid)
            return 1960.0

        settles = [{'t': now_ms - 26 * 3600_000, 'side': 'buy', 'exec': 1900.0, 'limit': 1905.0,
                    'vol': 500, 'quote': 'USDC', 'uid': '0x' + '99' * 56, 'dec': 6, 'blk': blk_26h}]
        seen = {settles[0]['uid']}
        by_uid = {settles[0]['uid']: settles[0]}
        block_ts = {}
        scan_state = {'last': 0, 'earliest': 0}

        with tempfile.TemporaryDirectory() as td, \
             patch.object(price_feed, '_settlement_logs', side_effect=fake_logs), \
             patch.object(price_feed, '_block_time_ms', side_effect=RuntimeError('rpc slow')), \
             patch.object(price_feed, '_order_info', side_effect=fake_limit):
            out_path = Path(td) / 'eth-settlements.json'
            # Step 1: captures recent 1h head + first backward burst, prunes 26h trade, still backfilling
            still_going = price_feed.step_settlements(
                'http://rpc.invalid', now_ms, latest, settles, seen, by_uid, block_ts, scan_state, {}, out_path
            )
            self.assertTrue(still_going)
            data1 = json.loads(out_path.read_bytes())
            self.assertEqual(data1['window_ms'], 24 * 3600_000)
            self.assertEqual(len(data1['trades']), 1)  # 26h pruned, recent captured
            self.assertEqual(data1['trades'][0]['t'], now_ms - 120_000)

            # Drive backfill to completion (~8 steps for 7200 blocks at 8*120=960 blocks/step)
            steps = 0
            while still_going and steps < 15:
                still_going = price_feed.step_settlements(
                    'http://rpc.invalid', now_ms, latest, settles, seen, by_uid, block_ts, scan_state, {}, out_path
                )
                steps += 1
            self.assertFalse(still_going)
            data_final = json.loads(out_path.read_bytes())
            self.assertEqual(data_final['from_block'], latest - price_feed.SETTLE_LOOKBACK_24H)
            self.assertEqual(data_final['to_block'], latest)
            self.assertFalse(data_final['backfilling'])
            self.assertEqual(len(data_final['trades']), 2)
            # 12h trade got accurate 12s-slot interpolated timestamp (~12h ago), NOT stamped as now_ms!
            t_12h = next(t for t in data_final['trades'] if t['vol'] == 50_000)
            self.assertEqual(t_12h['t'], now_ms - 3600 * 12_000)
            self.assertEqual(t_12h['limit'], 1960.0)

        # Verify _backfill_limits prioritizes largest trade volume first
        order = []
        with patch.object(price_feed, '_order_info', side_effect=lambda u, s, d, bdec=18, q_usd=1.0: (order.append(u), (2000.0, 0, None))[1]):
            price_feed._backfill_limits([
                {'uid': 'small', 'side': 'buy', 'vol': 100, 'dec': 6},
                {'uid': 'huge', 'side': 'sell', 'vol': 500_000, 'dec': 6},
                {'uid': 'mid', 'side': 'buy', 'vol': 25_000, 'dec': 6},
            ], batch=2)
        self.assertEqual(set(order), {'huge', 'mid'})

    def test_cex_medians_batch_covers_9_tokens_and_tolerates_exchange_failure(self):
        bn_res = {
            'ETHUSDT': 1460.0, 'BTCUSDT': 47740.0, 'LINKUSDT': 7.48, 'AAVEUSDT': 85.3,
            'COWUSDT': 0.0857, 'UNIUSDT': 3.946, 'LDOUSDT': 0.1989, 'PAXGUSDT': 3758.0,
        }
        cb_res = {
            'ETH': 1459.0, 'BTC': 47700.0, 'LINK': 7.47, 'AAVE': 85.1,
            'COW': 0.0855, 'UNI': 3.940, 'LDO': 0.1981, 'PAXG': 3754.0,
        }
        with patch.object(price_feed, '_binance_batch', return_value=bn_res), \
             patch.object(price_feed, '_coinbase_batch', return_value=cb_res), \
             patch.object(price_feed, '_kraken_batch', side_effect=RuntimeError('kraken down')), \
             ThreadPoolExecutor(max_workers=3) as pool:
            meds = price_feed._cex_medians_batch(pool)
        self.assertGreaterEqual(len(meds), 9)
        self.assertEqual(meds['eth'], (1459.5, 2))
        self.assertEqual(meds['wbtc'], (47720.0, 2))
        self.assertEqual(meds['cbbtc'], (47720.0, 2))
        self.assertEqual(meds['cow'], (0.0856, 2))
        self.assertEqual(meds['paxg'], (3756.0, 2))

    def test_multi_token_trade_decoding_and_rpc_failure_backoff(self):
        usdc = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        wbtc = price_feed.TOKEN_BY_ID['wbtc']['addr']
        cow = price_feed.TOKEN_BY_ID['cow']['addr']
        w = lambda n: f'{n:064x}'
        wa = lambda a: a[2:].rjust(64, '0')
        uid1 = bytes([0x33]) * 56
        uid2 = bytes([0x44]) * 56
        # Buy 0.5 WBTC (8 decimals) for 25,000 USDC -> $50,000 / WBTC
        wbtc_data = '0x' + wa(usdc) + wa(wbtc) + w(25_000 * 10**6) + w(5 * 10**7) + w(0) + w(6 * 32) + w(len(uid1)) + uid1.hex()
        dec_wbtc = price_feed._decode_trade({'data': wbtc_data, 'blockNumber': hex(20_000_000)})
        self.assertEqual(dec_wbtc['token'], 'wbtc')
        self.assertEqual(dec_wbtc['exec'], 50000.0)
        self.assertEqual(dec_wbtc['bdec'], 8)
        # Sell 10,000 COW (18 decimals) for 855 USDC -> $0.0855 / COW
        cow_data = '0x' + wa(cow) + wa(usdc) + w(10_000 * 10**18) + w(855 * 10**6) + w(0) + w(6 * 32) + w(len(uid2)) + uid2.hex()
        dec_cow = price_feed._decode_trade({'data': cow_data, 'blockNumber': hex(20_000_001)})
        self.assertEqual(dec_cow['token'], 'cow')
        self.assertEqual(dec_cow['exec'], 0.0855)
        self.assertEqual(dec_cow['side'], 'sell')

        # Persistent RPC failure returns False (backs off from 2s to 15s cadence)
        with tempfile.TemporaryDirectory() as td, \
             patch.object(price_feed, '_settlement_logs', side_effect=RuntimeError('rpc down')):
            out_path = Path(td) / 'eth-settlements.json'
            catching_up = price_feed.step_settlements(
                'http://rpc.invalid', 1_800_000_000_000, 20_010_000, [], set(), {}, {}, {'last': 0, 'earliest': 0}, {}, out_path
            )
            self.assertFalse(catching_up)
            self.assertTrue((Path(td) / 'wbtc-settlements.json').exists())
            self.assertTrue((Path(td) / 'cow-settlements.json').exists())

    def test_native_eth_extended_stables_and_eth_quoted_trades(self):
        usdc = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        usde = '0x4c9edd5852cd905f086c759e8383e09bff1e68b3'
        pyusd = '0x6c3ea9036406852006290770bedfcaba0e23a0e8'
        frxusd = '0xcacd6fd266af91b8aed52accc382b4e165586e29'
        cow = price_feed.TOKEN_BY_ID['cow']['addr']
        link = price_feed.TOKEN_BY_ID['link']['addr']
        w = lambda n: f'{n:064x}'
        wa = lambda a: a[2:].rjust(64, '0')

        def mk_log(sell_tok, buy_tok, sell_amt, buy_amt, blk, uid_byte, ts_sec=None):
            uid = bytes([uid_byte]) * 56
            data = '0x' + wa(sell_tok) + wa(buy_tok) + w(sell_amt) + w(buy_amt) + w(0) + w(6 * 32) + w(len(uid)) + uid.hex()
            lg = {
                'topics': [price_feed.TRADE_TOPIC],
                'data': data,
                'blockNumber': hex(blk),
                'transactionHash': '0x' + f'{blk:064x}',
            }
            if ts_sec is not None:
                lg['blockTimestamp'] = hex(ts_sec)
            return lg

        # 1. Native ETH (0xeeee...) buy against USDC -> token='eth', side='buy'
        dec_native = price_feed._decode_trade(mk_log(usdc, price_feed.NATIVE_ETH, 3000 * 10**6, 2 * 10**18, 20_000_000, 0x51))
        self.assertEqual(dec_native['token'], 'eth')
        self.assertEqual(dec_native['side'], 'buy')
        self.assertEqual(dec_native['exec'], 1500.0)
        self.assertEqual(dec_native['vol'], 3000)
        self.assertEqual(dec_native['quote'], 'USDC')

        # 2. Extended catalog USD stables: USDe (18 dec), frxUSD (18 dec), PYUSD (6 dec)
        dec_usde = price_feed._decode_trade(mk_log(usde, cow, 860 * 10**18, 10_000 * 10**18, 20_000_001, 0x52))
        self.assertEqual((dec_usde['token'], dec_usde['side'], dec_usde['quote'], dec_usde['exec'], dec_usde['vol']),
                         ('cow', 'buy', 'USDe', 0.086, 860))
        dec_frx = price_feed._decode_trade(mk_log(cow, frxusd, 10_000 * 10**18, 850 * 10**18, 20_000_002, 0x53))
        self.assertEqual((dec_frx['token'], dec_frx['side'], dec_frx['quote'], dec_frx['exec'], dec_frx['vol']),
                         ('cow', 'sell', 'frxUSD', 0.085, 850))
        dec_pyusd = price_feed._decode_trade(mk_log(pyusd, price_feed.NATIVE_ETH, 1460 * 10**6, 10**18, 20_000_003, 0x54))
        self.assertEqual((dec_pyusd['token'], dec_pyusd['side'], dec_pyusd['quote'], dec_pyusd['exec'], dec_pyusd['vol']),
                         ('eth', 'buy', 'PYUSD', 1460.0, 1460))

        # 3. Non-ETH token <-> WETH / native ETH decoded as exec_eth/vol_eth and converted via eth_usd_fn
        latest = 20_000_100
        now_ms = 1_800_000_000_000
        ts_recent = (now_ms - 60_000) // 1000
        # Buy 20,000 COW with 1 WETH at ETH=$1600 -> exec=$0.08, vol=$1600
        cow_weth = mk_log(price_feed.WETH_ADDR, cow, 10**18, 20_000 * 10**18, latest - 2, 0x61, ts_sec=ts_recent)
        # Sell 100 LINK for 0.5 native ETH at ETH=$1600 -> exec=$8.0, vol=$800
        link_eth = mk_log(link, price_feed.NATIVE_ETH, 100 * 10**18, 5 * 10**17, latest - 1, 0x62, ts_sec=ts_recent)
        # Dust COW/WETH trade ($0.16 < $1) must be skipped
        cow_dust = mk_log(price_feed.WETH_ADDR, cow, 10**14, 2 * 10**18, latest - 1, 0x63, ts_sec=ts_recent)
        # WETH <-> native ETH must NOT be captured as an ETH-quoted trade
        self.assertIsNone(price_feed._decode_trade(mk_log(price_feed.WETH_ADDR, price_feed.NATIVE_ETH, 10**18, 10**18, latest, 0x64)))

        seen_limits = []
        def fake_limit(uid, side, dec, base_dec=18, quote_usd=1.0):
            seen_limits.append((uid, side, dec, base_dec, quote_usd))
            return price_feed._round_price(0.081 if side == 'buy' else 7.95)

        logs_by_blk = {latest - 2: [cow_weth], latest - 1: [link_eth, cow_dust]}
        def fake_logs(_rpc, frm, to, _topics=None):
            return [lg for b, lgs in logs_by_blk.items() if frm <= b <= to for lg in lgs]

        with tempfile.TemporaryDirectory() as td, \
             patch.object(price_feed, '_settlement_logs', side_effect=fake_logs), \
             patch.object(price_feed, '_order_info', side_effect=fake_limit):
            out_path = Path(td) / 'eth-settlements.json'
            price_feed.step_settlements(
                'http://rpc.invalid', now_ms, latest, [], set(), {}, {}, {'last': 0, 'earliest': 0}, {},
                out_path, eth_usd_fn=lambda _t: 1600.0
            )
            cow_out = json.loads((Path(td) / 'cow-settlements.json').read_bytes())
            link_out = json.loads((Path(td) / 'link-settlements.json').read_bytes())
            self.assertEqual(cow_out['settle_schema'], price_feed.SETTLE_SCHEMA)
            self.assertEqual(len(cow_out['trades']), 1)  # dust filtered out
            c_tr = cow_out['trades'][0]
            self.assertEqual((c_tr['side'], c_tr['exec'], c_tr['vol'], c_tr['quote'], c_tr['quoteUsd']),
                             ('buy', 0.08, 1600, 'WETH', 1600.0))
            self.assertEqual(len(link_out['trades']), 1)
            l_tr = link_out['trades'][0]
            self.assertEqual((l_tr['side'], l_tr['exec'], l_tr['vol'], l_tr['quote'], l_tr['quoteUsd']),
                             ('sell', 8.0, 800, 'ETH', 1600.0))
            self.assertEqual({x[4] for x in seen_limits}, {1600.0})

        # 4. _order_limit converts ETH-quoted signed order amounts using quote_usd
        with patch.object(price_feed, '_get', return_value={'sellAmount': str(10**18), 'buyAmount': str(20_000 * 10**18)}):
            self.assertEqual(price_feed._order_limit('0x1', 'buy', 18, base_dec=18, quote_usd=1600.0), 0.08)
        with patch.object(price_feed, '_get', return_value={'sellAmount': str(100 * 10**18), 'buyAmount': str(5 * 10**17)}):
            self.assertEqual(price_feed._order_limit('0x2', 'sell', 18, base_dec=18, quote_usd=1600.0), 8.0)

        # 5. _eth_usd_at prefers 1s CEX within 2m, else linearly interpolated 5m d1 klines within 15m, else nearest
        cex = [{'t': now_ms - 30_000, 'p': 1602.0}, {'t': now_ms, 'p': 1605.0}]
        d1 = [[now_ms - 3600_000, 1550.0], [now_ms - 600_000, 1580.0], [now_ms - 300_000, 1590.0]]
        self.assertEqual(price_feed._eth_usd_at(now_ms - 25_000, cex, d1), 1602.0)
        self.assertEqual(price_feed._eth_usd_at(now_ms - 450_000, [], d1), 1585.0)  # midpoint interpolation
        self.assertEqual(price_feed._eth_usd_at(now_ms - 3500_000, cex, d1), 1550.0)
        self.assertEqual(price_feed._eth_usd_at(now_ms - 7200_000, [], d1), 1550.0)
        self.assertIsNone(price_feed._eth_usd_at(now_ms, [], []))

        # 6. _klines stamps each candle's close price at closeTime + 1 (clamped to now for open candle)
        now_sec = 1_800_000_120.0
        now_k = int(now_sec * 1000)
        fake_rows = [
            [now_k - 420_000, '0.085', '0.086', '0.084', '0.0858', '100', now_k - 120_001],  # closed 2m ago
            [now_k - 120_000, '0.0858', '0.0862', '0.0857', '0.0860', '50', now_k + 179_999],  # still open
        ]
        with patch.object(price_feed, '_get', return_value=fake_rows), \
             patch.object(price_feed.time, 'time', return_value=now_sec):
            kl = price_feed._klines('5m', 2, symbol='COWUSDT')
        self.assertEqual(kl, [[now_k - 120_000, 0.0858], [now_k, 0.086]])

    def test_l2_settlements_base_eth_weth_and_gnosis_gno_and_solvers_by_chain(self):
        base_cfg = price_feed.L2_CHAINS['base']
        base_usdc = '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913'
        base_weth = '0x4200000000000000000000000000000000000006'
        base_cbbtc = '0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf'
        w = lambda n: f'{n:064x}'
        wa = lambda a: a[2:].rjust(64, '0')

        def mk_log(sell_tok, buy_tok, sell_amt, buy_amt, blk, uid_byte, ts_sec):
            uid = bytes([uid_byte]) * 56
            data = '0x' + wa(sell_tok) + wa(buy_tok) + w(sell_amt) + w(buy_amt) + w(0) + w(6 * 32) + w(len(uid)) + uid.hex()
            return {
                'topics': [price_feed.TRADE_TOPIC], 'data': data,
                'blockNumber': hex(blk), 'blockTimestamp': hex(ts_sec),
                'transactionHash': '0x' + f'{blk:064x}',
            }

        latest = 50_000_000
        now_ms = 1_800_000_000_000
        ts_sec = (now_ms - 60_000) // 1000
        lgs = [
            mk_log(base_usdc, price_feed.NATIVE_ETH, 1500 * 10**6, 10**18, latest - 10, 0x71, ts_sec),
            mk_log(base_weth, base_usdc, 2 * 10**18, 3020 * 10**6, latest - 9, 0x72, ts_sec),
            mk_log(base_weth, base_cbbtc, 10 * 10**18, 3 * 10**7, latest - 8, 0x73, ts_sec),  # 0.3 cbBTC for 10 WETH @ $1500 -> $50k
        ]
        api_slugs = []

        def fake_limit(uid, side, dec, base_dec=18, quote_usd=1.0, api_slug='mainnet'):
            api_slugs.append(api_slug)
            return 1505.0

        with tempfile.TemporaryDirectory() as td, \
             patch.object(price_feed, '_settlement_logs', side_effect=lambda _r, f, t, _tp=None: [l for l in lgs if f <= int(l['blockNumber'], 16) <= t]), \
             patch.object(price_feed, '_order_info', side_effect=fake_limit):
            out_path = Path(td) / 'base' / 'eth-settlements.json'
            price_feed.step_settlements(
                'http://rpc.invalid', now_ms, latest, [], set(), {}, {}, {'last': 0, 'earliest': 0}, {},
                out_path, eth_usd_fn=lambda _t: 1500.0, chain_cfg=base_cfg,
            )
            base_eth = json.loads((Path(td) / 'base' / 'eth-settlements.json').read_bytes())
            base_btc = json.loads((Path(td) / 'base' / 'cbbtc-settlements.json').read_bytes())
            self.assertEqual(len(base_eth['trades']), 2)  # native ETH + WETH aggregated!
            self.assertEqual({t['side'] for t in base_eth['trades']}, {'buy', 'sell'})
            self.assertEqual(len(base_btc['trades']), 1)
            self.assertEqual((base_btc['trades'][0]['exec'], base_btc['trades'][0]['vol'], base_btc['trades'][0]['quote']), (50000.0, 15000, 'WETH'))
            self.assertEqual(set(api_slugs), {'base'})

        # Gnosis GNO <-> native xDAI decoding + multi-chain CMS solver map
        gno_cfg = price_feed.L2_CHAINS['gnosis']
        gno_dec = price_feed._decode_trade(
            mk_log('0x9c58bacc331c9aa871afd802db6379a98e80cedb', price_feed.NATIVE_ETH, 10 * 10**18, 800 * 10**18, 49_000_000, 0x74, ts_sec),
            gno_cfg['token_by_addr'], gno_cfg['stables'], gno_cfg['eth_quotes'],
        )
        self.assertEqual((gno_dec['token'], gno_dec['side'], gno_dec['exec'], gno_dec['vol'], gno_dec['quote']),
                         ('gno', 'sell', 80.0, 800, 'xDAI'))
        cms_payload = {'data': [{
            'displayName': 'Rizzolver',
            'solver_networks': [
                {'address': '0x0000000000000000000000000000000000000001', 'network': {'chainId': 1}},
                {'address': '0x0000000000000000000000000000000000000002', 'network': {'chainId': 8453}},
            ],
        }]}
        with patch.object(price_feed, '_get', return_value=cms_payload):
            by_chain = price_feed._cms_solvers_by_chain()
        self.assertEqual(by_chain[1]['0x0000000000000000000000000000000000000001'], 'Rizzolver')
        self.assertEqual(by_chain[8453]['0x0000000000000000000000000000000000000002'], 'Rizzolver')

        # Arbitrum RPC returns blockTimestamp='0x0' on eth_getLogs; must NOT record t=0 and prune all trades!
        arb_cfg = price_feed.L2_CHAINS['arbitrum']
        arb_usdc = '0xaf88d065e77c8cc2239327c5edb3a432268e5831'
        arb_weth = '0x82af49447d8a07e3bd95bd0d56f35241523fbab1'
        arb_log = mk_log(arb_weth, arb_usdc, 10**18, 1500 * 10**6, latest - 100, 0x75, 0)
        arb_log['blockTimestamp'] = '0x0'
        with tempfile.TemporaryDirectory() as td, \
             patch.object(price_feed, '_settlement_logs', side_effect=lambda _r, f, t, _tp=None: [arb_log] if f <= latest - 100 <= t else []), \
             patch.object(price_feed, '_block_time_ms', return_value=now_ms - 28_000), \
             patch.object(price_feed, '_order_info', return_value=(1495.0, 0, None)):
            arb_out = Path(td) / 'arbitrum' / 'eth-settlements.json'
            price_feed.step_settlements(
                'http://rpc.invalid', now_ms, latest, [], set(), {}, {}, {'last': 0, 'earliest': 0}, {},
                arb_out, eth_usd_fn=lambda _t: 1500.0, chain_cfg=arb_cfg,
            )
            arb_eth = json.loads(arb_out.read_bytes())
            self.assertEqual(len(arb_eth['trades']), 1)
            self.assertEqual(arb_eth['trades'][0]['t'], now_ms - 28_000)

        # FlashLoanRouter emits Settlement(realSolver) alongside GPv2Settlement's Settlement(FLASHLOAN_ROUTER);
        # _ingest_logs must always pick realSolver regardless of log order and overwrite prior router addr on rescan.
        real_solver = '0xbee162fa5ae892be74f3f3e01c23da89adbccccc'
        txh = '0x' + '55' * 32
        trade_lg = mk_log(base_usdc, price_feed.NATIVE_ETH, 1500 * 10**6, 10**18, latest - 5, 0x76, ts_sec)
        trade_lg['address'] = price_feed.SETTLEMENT
        trade_lg['transactionHash'] = txh
        flr_settle = {'address': price_feed.FLASHLOAN_ROUTER, 'transactionHash': txh,
                      'topics': [price_feed.SETTLE_TOPIC, '0x' + real_solver[2:].rjust(64, '0')]}
        gpv2_settle = {'address': price_feed.SETTLEMENT, 'transactionHash': txh,
                       'topics': [price_feed.SETTLE_TOPIC, '0x' + price_feed.FLASHLOAN_ROUTER[2:].rjust(64, '0')]}
        for ordered in ([flr_settle, gpv2_settle, trade_lg], [gpv2_settle, flr_settle, trade_lg]):
            nt, sn, bu, bts = [], set(), {}, {}
            price_feed._ingest_logs(ordered, nt, sn, bu, bts, decode_fn=lambda lg: price_feed._decode_trade(
                lg, base_cfg['token_by_addr'], base_cfg['stables'], base_cfg['eth_quotes']))
            self.assertEqual(len(nt), 1)
            self.assertEqual(nt[0]['solverAddr'], real_solver)
            # Rescanning an existing trade previously stamped with FLASHLOAN_ROUTER upgrades it to real_solver
            uid = nt[0]['uid']
            existing = {'uid': uid, 'solverAddr': price_feed.FLASHLOAN_ROUTER}
            price_feed._ingest_logs(ordered, [], {uid}, {uid: existing}, {}, decode_fn=lambda lg: price_feed._decode_trade(
                lg, base_cfg['token_by_addr'], base_cfg['stables'], base_cfg['eth_quotes']))
            self.assertEqual(existing['solverAddr'], real_solver)

    def test_partner_fee_parsing_and_persistence(self):
        # Dict partnerFee (Kerberus 100 bps, Safe Wallet Swaps 70 bps)
        self.assertEqual(
            price_feed._parse_partner_fee(json.dumps({'appCode': 'Kerberus', 'metadata': {'partnerFee': {'volumeBps': 100}}})),
            (100, 'Kerberus'),
        )
        # List partnerFee (Trust Wallet 70 bps, Jumper 2 bps + priceImprovementBps ignored as non-volume)
        self.assertEqual(
            price_feed._parse_partner_fee(json.dumps({'appCode': 'Trust wallet', 'metadata': {'partnerFee': [{'volumeBps': 70}]}})),
            (70, 'Trust wallet'),
        )
        self.assertEqual(
            price_feed._parse_partner_fee(json.dumps({'appCode': 'Jumper CoW', 'metadata': {'partnerFee': [{'volumeBps': 2}, {'priceImprovementBps': 9900}]}})),
            (2, 'Jumper CoW'),
        )
        # No partnerFee / malformed JSON -> (0, ...)
        self.assertEqual(price_feed._parse_partner_fee(json.dumps({'appCode': 'CoW Swap', 'metadata': {}})), (0, 'CoW Swap'))
        self.assertEqual(price_feed._parse_partner_fee('{bad json'), (0, None))

        # _order_info extracts limit, partnerBps, and appCode in one API call and _backfill_limits persists them
        fake_order = {
            'sellAmount': str(1498_737200), 'buyAmount': str(10**18),
            'fullAppData': json.dumps({'appCode': 'Kerberus', 'metadata': {'partnerFee': {'volumeBps': 100}}}),
        }
        with patch.object(price_feed, '_get', return_value=fake_order):
            lim, pf_bps, app = price_feed._order_info('0xabc', 'buy', 6, base_dec=18)
        self.assertEqual((lim, pf_bps, app), (1498.7372, 100, 'Kerberus'))

        # Existing trade with limit already set but missing partner_bps is backfilled without dropping limit
        tr = {'uid': '0xabc', 'side': 'buy', 'vol': 58284, 'dec': 6, 'bdec': 18, 'limit': 1498.7372}
        with patch.object(price_feed, '_order_info', return_value=(1498.7372, 100, 'Kerberus')):
            price_feed._backfill_limits([tr], batch=10)
        self.assertEqual((tr['limit'], tr['partner_bps'], tr['app']), (1498.7372, 100, 'Kerberus'))


if __name__ == '__main__':
    unittest.main()
