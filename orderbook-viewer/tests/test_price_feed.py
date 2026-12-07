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

        def fake_limit(uid, side, dec, base_dec=18):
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
             patch.object(price_feed, '_order_limit', side_effect=fake_limit):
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
        with patch.object(price_feed, '_order_limit', side_effect=lambda u, s, d, bdec=18: (order.append(u), 2000.0)[1]):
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


if __name__ == '__main__':
    unittest.main()
