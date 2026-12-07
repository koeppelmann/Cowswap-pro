"""Unit tests for data accuracy fixes: yield USD tokens, funded pair ranking, EVM ref sanity, wallet budget dedup, Base AMM factories, and TWAP owner normalization."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import amm
import build
import funding
import twap


class DataAccuracyTests(unittest.TestCase):
    def test_looks_stable_keeps_yield_bearing_usd_vaults_tradeable(self):
        for vault in ('stUSDS', 'sUSDS', 'sUSDe', 'scrvUSD', 'syrupUSDC', 'USDY', 'wUSDM', 'sfrxUSD', 'apxUSD', 'apyUSD', 'sDAI'):
            self.assertFalse(build.looks_stable(vault), f'{vault} must not be classified as a pegged stable')
        for pegged in ('USDC', 'USDC.e', 'USDbC', 'USDT', 'USDT0', 'USD₮0', 'DAI', 'USDS', 'USDe', 'pyUSD', 'crvUSD', 'GHO', 'FRAX'):
            self.assertTrue(build.looks_stable(pegged), f'{pegged} should be classified as a pegged stable')

    def test_derive_pairs_ignores_unfunded_spam_when_groups_supplied(self):
        usdc = '0x833589fcd6edb6e08f4c7c32d4f71b54bda02913'
        spam_tok = '0x' + '11' * 20
        real_tok = '0x' + '22' * 20
        spam_owner = '0x' + 'aa' * 20
        real_owner = '0x' + 'bb' * 20
        metadata = {
            usdc: {'symbol': 'USDC', 'decimals': 6},
            spam_tok: {'symbol': 'SPAM', 'decimals': 18},
            real_tok: {'symbol': 'REAL', 'decimals': 18},
        }
        prices = {usdc: 10**12, spam_tok: 10**18, real_tok: 10**18}
        orders = [
            # $1B unfunded spam bid
            {'sellToken': usdc, 'buyToken': spam_tok, 'owner': spam_owner,
             'remaining_sell_atoms': str(10**15), 'remaining_buy_atoms': str(10**27),
             'partiallyFillable': True, 'feeAmount': '0', 'funding_condition': 'none'},
            # $500 funded real bid
            {'sellToken': usdc, 'buyToken': real_tok, 'owner': real_owner,
             'remaining_sell_atoms': str(500 * 10**6), 'remaining_buy_atoms': str(500 * 10**18),
             'partiallyFillable': True, 'feeAmount': '0', 'funding_condition': 'none'},
        ]
        groups = [
            {'owner': spam_owner, 'sell_token': usdc, 'balance_atoms': '0', 'allowance_atoms': '0'},
            {'owner': real_owner, 'sell_token': usdc, 'balance_atoms': str(500 * 10**6), 'allowance_atoms': str(500 * 10**6)},
        ]
        pairs = build.derive_pairs(orders, metadata, {usdc}, prices, limit=1, groups=groups, usdc=usdc)
        self.assertEqual([p['base_token'] for p in pairs], [real_tok])

    def test_summary_caps_cross_pair_wallet_buy_budget_and_drops_phantom_evm_ref(self):
        usdc = '0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d'  # BNB USDC (18 dec)
        tok_a = '0x' + '11' * 20
        tok_b = '0x' + '22' * 20
        phantom = '0x' + '33' * 20
        buyer = '0x' + 'aa' * 20
        seller = '0x' + 'bb' * 20
        block_hash = '0x' + 'cc' * 32
        now = int(time.time())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / 'work'
            source_dir = work / 'source'
            funding_dir = work / 'funding'
            source_dir.mkdir(parents=True)
            funding_dir.mkdir(parents=True)
            orders = [
                # Same buyer bids $1,000 USDC on both tok_a and tok_b with only $1,000 total USDC balance
                {'uid': '0x' + '01' * 56, 'sellToken': usdc, 'buyToken': tok_a, 'owner': buyer,
                 'sellAmount': str(1000 * 10**18), 'buyAmount': str(1000 * 10**18),
                 'remaining_sell_atoms': str(1000 * 10**18), 'remaining_buy_atoms': str(1000 * 10**18),
                 'kind': 'sell', 'partiallyFillable': True, 'validTo': now + 3600, 'validFrom': 0,
                 'classification': 'limit', 'feeAmount': '0', 'sellTokenBalance': 'erc20',
                 'historical_executed_atoms': '0', 'funding_condition': 'none', 'invalidated': False, 'valid_at_reference': True},
                {'uid': '0x' + '02' * 56, 'sellToken': usdc, 'buyToken': tok_b, 'owner': buyer,
                 'sellAmount': str(1000 * 10**18), 'buyAmount': str(1000 * 10**18),
                 'remaining_sell_atoms': str(1000 * 10**18), 'remaining_buy_atoms': str(1000 * 10**18),
                 'kind': 'sell', 'partiallyFillable': True, 'validTo': now + 3600, 'validFrom': 0,
                 'classification': 'limit', 'feeAmount': '0', 'sellTokenBalance': 'erc20',
                 'historical_executed_atoms': '0', 'funding_condition': 'none', 'invalidated': False, 'valid_at_reference': True},
                # Phantom $10M sell order on illiquid token
                {'uid': '0x' + '03' * 56, 'sellToken': phantom, 'buyToken': usdc, 'owner': seller,
                 'sellAmount': str(100 * 10**18), 'buyAmount': str(10_000_000 * 10**18),
                 'remaining_sell_atoms': str(100 * 10**18), 'remaining_buy_atoms': str(10_000_000 * 10**18),
                 'kind': 'sell', 'partiallyFillable': False, 'validTo': now + 3600, 'validFrom': 0,
                 'classification': 'limit', 'feeAmount': '0', 'sellTokenBalance': 'erc20',
                 'historical_executed_atoms': '0', 'funding_condition': 'none', 'invalidated': False, 'valid_at_reference': True},
            ]
            sanitized = {'orders': [{**o, 'strict_limit_order': True} for o in orders], 'classification_summary': {'excluded_candidates': {}}}
            (source_dir / 'sanitized-orders.json').write_text(json.dumps(sanitized))
            comp = {
                'auctionId': 42,
                'auctionStartBlock': 100,
                'auction': {
                    'orders': [o['uid'] for o in orders],
                    'prices': {
                        usdc: str(10**18),
                        tok_a: str(10**18),
                        tok_b: str(10**18),
                        phantom: str(100_000 * 10**18),  # bogus $100k per token -> $10M sell order
                    },
                },
            }
            (source_dir / 'competition.private.json').write_text(json.dumps(comp))
            state = {
                'auction_id': 42,
                'reference_state': {'block_number': 100, 'block_hash': block_hash, 'timestamp': now},
                'block_hash': block_hash,
                'groups': [
                    {'owner': buyer, 'sell_token': usdc, 'balance_atoms': str(1000 * 10**18), 'allowance_atoms': str(1000 * 10**18)},
                    {'owner': seller, 'sell_token': phantom, 'balance_atoms': str(100 * 10**18), 'allowance_atoms': str(100 * 10**18)},
                ],
                'orders': orders,
                'metadata': {
                    usdc: {'symbol': 'USDC', 'decimals': 18},
                    tok_a: {'symbol': 'TOKA', 'decimals': 18},
                    tok_b: {'symbol': 'TOKB', 'decimals': 18},
                    phantom: {'symbol': 'FAKEICP', 'decimals': 18},
                },
                'getter_errors': [],
                'source_orders_sha256': build.digest(source_dir / 'sanitized-orders.json'),
            }
            (funding_dir / 'funding-state.json').write_text(json.dumps(state))
            (funding_dir / 'eth-conversions.json').write_text(json.dumps({'block_hash': block_hash, 'tokens': {}}))
            with patch.object(build, 'collect_twap_schedules', return_value={'schedules': [], 'metadata': {}, 'coverage': {'status': 'available'}}), \
                 patch.object(build, 'dexscreener_prices', return_value={phantom: (None, 0.0)}):
                snap = build.build_snapshot(work, source_dir=source_dir, funding_dir=funding_dir, network='bnb')
            # Cross-pair buyer with $1,000 USDC must not be double-counted as $2,000
            self.assertAlmostEqual(snap['summary']['buy_volume_usd'], 1000.0, places=2)
            # Phantom token's bogus reference must be dropped so sell_volume_usd is $0, not $10M
            phantom_pair = next(p for p in snap['pairs'] if p['base_token'] == phantom)
            self.assertFalse(phantom_pair['reference_available'])
            self.assertAlmostEqual(snap['summary']['sell_volume_usd'], 0.0, places=2)

    def test_base_amm_factories_and_state_view_configured(self):
        self.assertIn('0x8909dc15e40173ff4699343b6eb8132c65e18ec6', amm.FACTORIES_BY_NETWORK['base'])
        self.assertNotEqual(amm.STATE_VIEW_BY_NETWORK['base'], amm.STATE_VIEW_BY_NETWORK['mainnet'])

    def test_twap_decode_created_lowercases_topic_owner(self):
        static = b''.join([
            funding.addr('0x' + '11' * 20),
            funding.addr('0x' + '22' * 20),
            funding.addr('0x' + '33' * 20),
            funding.word(1000),
            funding.word(900),
            funding.word(1700000000),
            funding.word(2),
            funding.word(3600),
            funding.word(0),
            b'\x00' * 32,
        ])
        encoded = funding.word(32) + funding.addr(twap.HANDLER) + b'\x00' * 32 + funding.word(96) + funding.blob(static)
        row = twap.decode_created({
            'data': '0x' + encoded.hex(),
            'topics': [twap.CREATED, '0x' + '00' * 12 + 'AbCdEf' + '00' * 17],
            'transactionHash': '0x' + '11' * 32,
            'blockNumber': '0x10',
            'logIndex': '0x0',
        })
        self.assertEqual(row['owner'], row['owner'].lower())

    def test_symbol_value_rejects_empty_or_control_bytes32(self):
        self.assertEqual(funding.symbol_value(b'MKR' + b'\x00' * 29), 'MKR')
        with self.assertRaises(AssertionError):
            funding.symbol_value(b'\x00' * 32)
        with self.assertRaises(AssertionError):
            funding.symbol_value(b'\x01BAD' + b'\x00' * 28)

    def test_twap_merge_gaps_coalesces_adjacent_and_overlapping_intervals(self):
        merged = twap._merge_gaps([
            {'from_block': 100, 'to_block': 150},
            {'from_block': 151, 'to_block': 200},
            {'from_block': 120, 'to_block': 180},
            {'from_block': 300, 'to_block': 310},
        ])
        self.assertEqual(merged, [
            {'from_block': 100, 'to_block': 200},
            {'from_block': 300, 'to_block': 310},
        ])

    def test_derive_pairs_values_asks_at_reference_price_and_caps_shared_wallet_budget(self):
        usdc = '0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48'
        real_tok = '0x1111111111111111111111111111111111111111'
        dust_tok = '0x2222222222222222222222222222222222222222'
        meta = {
            usdc: {'symbol': 'USDC', 'decimals': 6},
            real_tok: {'symbol': 'REAL', 'decimals': 18},
            dust_tok: {'symbol': 'DUST', 'decimals': 18},
        }
        # USDC price=1e12 (6dec -> 1e18 per $1), REAL=$10 (1e1), DUST=$1 (1e0)
        prices = {usdc: 10**12, real_tok: 10, dust_tok: 1}
        orders = [
            # Dust ask: selling 1 DUST ($1 ref) asking for $1,000,000 limit! Must be valued at $1, NOT $1M!
            {'sellToken': dust_tok, 'buyToken': usdc, 'owner': '0xaa',
             'remaining_sell_atoms': str(10**18), 'remaining_buy_atoms': str(1_000_000 * 10**6),
             'partiallyFillable': True, 'feeAmount': '0', 'sellTokenBalance': 'erc20'},
            # Real ask: selling 500 REAL ($5,000 ref)
            {'sellToken': real_tok, 'buyToken': usdc, 'owner': '0xbb',
             'remaining_sell_atoms': str(500 * 10**18), 'remaining_buy_atoms': str(5_000 * 10**6),
             'partiallyFillable': True, 'feeAmount': '0', 'sellTokenBalance': 'erc20'},
        ]
        groups = [
            {'owner': '0xaa', 'sell_token': dust_tok, 'balance_atoms': str(10**18), 'allowance_atoms': str(10**18)},
            {'owner': '0xbb', 'sell_token': real_tok, 'balance_atoms': str(500 * 10**18), 'allowance_atoms': str(500 * 10**18)},
        ]
        pairs = build.derive_pairs(orders, meta, {usdc}, prices, limit=10, groups=groups, usdc=usdc)
        self.assertEqual([p['id'] for p in pairs], ['real', 'dust'])


if __name__ == '__main__':
    unittest.main()
