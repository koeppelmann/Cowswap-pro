"""Unit tests for live price_feed.py: parallel CEX polling, block timestamps, retry on failed mid, 1h window trim, and settlement/CMS decoding."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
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


if __name__ == '__main__':
    unittest.main()
