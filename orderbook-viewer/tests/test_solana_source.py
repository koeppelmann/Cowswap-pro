"""Unit tests for Solana collector: limit-class filtering, partial fills, expiry, and cowapi pacing."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cowapi
import solana_source


class SolanaSourceTests(unittest.TestCase):
    def test_filters_non_limit_invalidated_expired_and_computes_partial_remaining(self):
        usdc = 'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
        sol = 'So11111111111111111111111111111111111111112'
        now = int(time.time())
        limit_app = json.dumps({'metadata': {'orderClass': {'orderClass': 'limit'}}})
        market_app = json.dumps({'metadata': {'orderClass': {'orderClass': 'market'}}})
        comp = {
            'auctionId': 123,
            'auctionStartSlot': 999,
            'auction': {
                'orders': ['uid-partial', 'uid-market', 'uid-expired', 'uid-invalidated'],
                'prices': {usdc: '1000000000000', sol: '150000000000'},
            },
        }
        order_map = {
            'uid-partial': {
                'uid': 'uid-partial', 'sellToken': sol, 'buyToken': usdc,
                'sellAmount': '10000000000', 'buyAmount': '1500000000',
                'kind': 'sell', 'partiallyFillable': True, 'validTo': now + 3600,
                'owner': 'OwnerBase58Case', 'status': 'open', 'fullAppData': limit_app,
                'executedSellAmountBeforeFees': '4000000000', 'executedBuyAmount': '600000000',
            },
            'uid-market': {
                'uid': 'uid-market', 'sellToken': sol, 'buyToken': usdc,
                'sellAmount': '1000000000', 'buyAmount': '150000000',
                'kind': 'sell', 'partiallyFillable': False, 'validTo': now + 3600,
                'owner': 'OwnerBase58Case', 'status': 'open', 'fullAppData': market_app,
                'executedSellAmountBeforeFees': '0',
            },
            'uid-expired': {
                'uid': 'uid-expired', 'sellToken': sol, 'buyToken': usdc,
                'sellAmount': '1000000000', 'buyAmount': '150000000',
                'kind': 'sell', 'partiallyFillable': True, 'validTo': now - 10,
                'owner': 'OwnerBase58Case', 'status': 'open', 'fullAppData': limit_app,
                'executedSellAmountBeforeFees': '0',
            },
            'uid-invalidated': {
                'uid': 'uid-invalidated', 'sellToken': sol, 'buyToken': usdc,
                'sellAmount': '1000000000', 'buyAmount': '150000000',
                'kind': 'sell', 'partiallyFillable': True, 'validTo': now + 3600,
                'owner': 'OwnerBase58Case', 'status': 'open', 'invalidated': True, 'fullAppData': limit_app,
                'executedSellAmountBeforeFees': '0',
            },
        }
        jup_meta = {
            usdc: {'symbol': 'USDC', 'decimals': 6, 'usd_price': 1.0},
            sol: {'symbol': 'SOL', 'decimals': 9, 'usd_price': 150.0},
        }

        def fake_cowapi(url, *, refresh=False, deadline=None):
            if url.endswith('/solver_competition/latest'):
                return comp
            uid = url.rsplit('/', 1)[-1]
            return order_map[uid]

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(solana_source.cowapi, 'get_json', side_effect=fake_cowapi) as cow_call, \
             patch.object(solana_source, '_jupiter', return_value=jup_meta):
            src = Path(tmp) / 'source'
            fnd = Path(tmp) / 'funding'
            state = solana_source.collect(src, fnd)
            self.assertEqual(cow_call.call_count, 5)
            by_uid = {o['uid']: o for o in state['orders']}
            self.assertNotIn('uid-market', by_uid)
            self.assertNotIn('uid-invalidated', by_uid)
            self.assertIn('uid-partial', by_uid)
            partial = by_uid['uid-partial']
            self.assertEqual(partial['historical_executed_atoms'], '4000000000')
            self.assertEqual(partial['remaining_sell_atoms'], '6000000000')
            self.assertEqual(partial['remaining_buy_atoms'], '900000000')
            self.assertTrue(partial['valid_at_reference'])
            self.assertIn('uid-expired', by_uid)
            self.assertFalse(by_uid['uid-expired']['valid_at_reference'])
            sanitized = json.loads((src / 'sanitized-orders.json').read_text())
            self.assertEqual(sanitized['classification_summary']['excluded_candidates']['different_declared_class'], 1)

    def test_propagates_cowapi_throttled_instead_of_publishing_partial_book(self):
        comp = {'auctionId': 123, 'auctionStartSlot': 999, 'auction': {'orders': ['uid-1'], 'prices': {}}}

        def fake_cowapi(url, *, refresh=False, deadline=None):
            if url.endswith('/solver_competition/latest'):
                return comp
            raise cowapi.Throttled(60)

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(solana_source.cowapi, 'get_json', side_effect=fake_cowapi):
            with self.assertRaises(cowapi.Throttled):
                solana_source.collect(Path(tmp) / 'source', Path(tmp) / 'funding')


if __name__ == '__main__':
    unittest.main()
