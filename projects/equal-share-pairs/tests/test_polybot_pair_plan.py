from decimal import Decimal as D
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from polybot_pair_plan import draft_pair, register_model, confirmed_position_risk
from fok_reconciliation import FokReconciliation


def inputs():
    legs = [dict(id='a', token='yes', price='.68', quantity='14.70'),
            dict(id='b', token='no', price='.29', quantity='34.48')]
    for leg in legs:
        leg.update(tick='.01', min_shares='1', fee_cap='.01', fee_asset='collateral',
            fee_reference='SYNTHETIC:absolute cap for planned qty')
    params = dict(mapping=dict(condition='c', tokens=['yes', 'no'], collateral='SYNTHETIC:USD',
        reference='SYNTHETIC:binary payout assumption'), additional_costs='.02', cost_reference='SYNTHETIC:extra')
    return legs, params


def fixture():
    legs, params = inputs()
    return draft_pair('c', legs, **params)


def synthetic_snapshot(journal):
    state = journal.state(); account = journal.account(); orders = {}
    for oid, order in state['orders'].items():
        qty, debit, _ = journal.totals(state, order)
        status = 'filled' if qty == D(order['quantity']) else 'cancelled' if not qty else 'cancelled_with_fill'
        orders[oid] = dict(exchange_id=order['exchange_id'], trade_ids=list(order['trades']),
            status=status, quantity=str(qty), debit=str(debit))
    return dict(source='synthetic', complete=True, revision=state['revision'], orders=orders,
        cash=account['cash'], positions=account['positions'])


class PlannerTests(unittest.TestCase):
    def test_equalize_never_increase(self):
        p = fixture()
        self.assertEqual([D(l['quantity']) for l in p['legs']], [D('14.7')] * 2)
        self.assertEqual(list(map(D, p['discarded_quantities'])), [D(0), D('19.78')])
        self.assertEqual(D(p['total_limit_cost']), D('14.299'))
        self.assertEqual(D(p['floor_at_limits']), D('.401'))
        self.assertTrue(p['synthetic_plan_ready'])

    def test_round_down_before_minimum(self):
        legs, params = inputs(); legs[0]['quantity'] = '14.709'
        legs[0].update(tick=D('.01'), min_shares=D('1'))
        self.assertEqual(D(draft_pair('c', legs, **params)['quantity']), D('14.70'))
        self.assertEqual(draft_pair('c', legs, **params)['market_constraints'][0]['tick'], '0.01')
        legs[0]['min_shares'] = '14.705'
        self.assertIn('a:below_minimum_after_equalizing', draft_pair('c', legs, **params)['blocking_reasons'])

    def test_different_minimum_on_second_leg(self):
        legs, params = inputs(); legs[1]['min_shares'] = '20'
        self.assertFalse(draft_pair('c', legs, **params)['synthetic_plan_ready'])

    def test_unknown_fee_not_zero(self):
        legs, params = inputs(); legs[0]['fee_cap'] = None
        p = draft_pair('c', legs, **params)
        self.assertIsNone(p['floor_at_limits']); self.assertFalse(p['synthetic_plan_ready'])

    def test_unknown_other_costs_not_zero(self):
        legs, params = inputs(); params['additional_costs'] = None
        self.assertIsNone(draft_pair('c', legs, **params)['total_limit_cost'])

    def test_exact_zero_rejected_and_tiny_plus_allowed(self):
        legs, params = inputs(); params['additional_costs'] = '.421'
        self.assertFalse(draft_pair('c', legs, **params)['synthetic_plan_ready'])
        params['additional_costs'] = '.420999999999'
        self.assertTrue(draft_pair('c', legs, **params)['synthetic_plan_ready'])

    def test_limits_not_best_price_define_budget(self):
        legs, params = inputs(); legs[1]['price'] = '.33'
        self.assertFalse(draft_pair('c', legs, **params)['synthetic_plan_ready'])

    def test_share_fee_not_supported_as_collateral_fee(self):
        legs, params = inputs(); legs[0]['fee_asset'] = 'shares'
        self.assertIn('a:collateral_fee_model_not_confirmed', draft_pair('c', legs, **params)['blocking_reasons'])

    def test_fee_reference_required_even_zero_cap(self):
        legs, params = inputs(); legs[0].update(fee_cap='0', fee_reference='')
        self.assertFalse(draft_pair('c', legs, **params)['synthetic_plan_ready'])

    def test_missing_mapping_and_cost_reference(self):
        legs, params = inputs(); params.update(mapping=None, cost_reference=None)
        p = draft_pair('c', legs, **params)
        self.assertIn('binary_rules_mapping_unknown', p['blocking_reasons'])
        self.assertIn('cost_reference_unknown', p['blocking_reasons'])

    def test_wrong_mapping_rejected(self):
        legs, params = inputs(); params['mapping']['tokens'] = ['yes', 'other']
        with self.assertRaises(ValueError): draft_pair('c', legs, **params)

    def test_unknown_tick_and_minimum(self):
        legs, params = inputs(); del legs[0]['tick']; del legs[1]['min_shares']
        p = draft_pair('c', legs, **params)
        self.assertIn('a:tick_unknown', p['blocking_reasons'])
        self.assertIn('b:minimum_unknown', p['blocking_reasons'])

    def test_off_tick_rejected(self):
        legs, params = inputs(); legs[0]['price'] = '.681'
        with self.assertRaises(ValueError): draft_pair('c', legs, **params)

    def test_duplicate_identity_rejected(self):
        legs, params = inputs(); legs[1]['id'] = 'a'
        with self.assertRaises(ValueError): draft_pair('c', legs, **params)

    def test_invalid_numbers_and_negative_expenses(self):
        for value in ('NaN', 'Infinity', True, '-.1'):
            legs, params = inputs(); legs[0]['fee_cap'] = value
            with self.subTest(value=value), self.assertRaises(ValueError): draft_pair('c', legs, **params)

    def test_no_fill_or_live_claim(self):
        p = fixture()
        for key in ('live_admitted', 'fills_confirmed', 'available_depth_verified', 'two_fok_orders_are_atomic'):
            self.assertFalse(p[key])
        self.assertIsNone(p['realized_pnl'])


class JournalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.path = Path(self.tmp.name) / 'model.db'
        self.j = FokReconciliation(self.path, capital='20', require_budget=True)
        self.p = fixture()

    def tearDown(self):
        self.j.close(); self.tmp.cleanup()

    def register(self):
        self.assertTrue(register_model(self.j, 'policy', 'pair', self.p)['ok'])

    def test_register_not_prepare_or_fill(self):
        self.register()
        self.assertEqual(self.j.state()['orders'], {})
        self.assertEqual(D(self.j.account()['budget_funding_required']), D(self.p['total_limit_cost']))

    def test_unknown_draft_leaves_journal_unchanged(self):
        legs, params = inputs(); params['additional_costs'] = None
        state = self.j.state()
        self.assertFalse(register_model(self.j, 'unknown', 'pair', draft_pair('c', legs, **params))['ok'])
        self.assertEqual(self.j.state(), state)

    def test_insufficient_funds_block_before_first_leg(self):
        self.j.close(); self.path = Path(self.tmp.name) / 'small.db'
        self.j = FokReconciliation(self.path, capital='10', require_budget=True)
        self.register()
        self.assertFalse(self.j.prepare('prepare', 'pair', [self.p['legs'][0]])['ok'])
        self.assertEqual(self.j.state()['orders'], {})

    def test_idempotence_and_restart(self):
        self.register(); before = self.j.state()
        self.j.close(); self.j = FokReconciliation(self.path, require_budget=True)
        self.assertTrue(register_model(self.j, 'policy', 'pair', self.p)['ok'])
        self.assertEqual(self.j.state(), before)
        self.assertTrue(self.j.prepare('prepare', 'pair', self.p['legs'])['ok'])
        a = self.j.account()
        self.assertTrue(self.j.prepare('prepare', 'pair', self.p['legs'])['ok'])
        self.assertEqual(self.j.account(), a)

    def test_timeout_not_a_fill_or_pair(self):
        self.register(); self.j.prepare('prepare', 'pair', self.p['legs'])
        self.j.response('timeout', 'a', 'timeout')
        r = confirmed_position_risk(self.j, 'pair')
        self.assertEqual(r['status'], 'empty'); self.assertFalse(r['all_orders_closed'])
        self.assertEqual(list(map(D, r['confirmed_quantities'])), [D(0), D(0)])
        self.assertGreater(D(self.j.account()['reserved']), 0)
        self.j.close(); self.j = FokReconciliation(self.path, require_budget=True)
        self.assertTrue(self.j.account()['blocked'])

    def test_one_leg_full_fill_is_unpaired_not_income(self):
        self.register(); self.j.prepare('prepare', 'pair', self.p['legs'])
        self.j.response('ack', 'a', 'matched', 'ex-a')
        self.assertTrue(self.j.trade('fill', 'a', 'trade-a', 'CONFIRMED', token='yes',
            exchange_id='ex-a', quantity='14.70', gross='9.996', fee='.01')['ok'])
        r = confirmed_position_risk(self.j, 'pair')
        self.assertEqual(r['status'], 'unpaired')
        self.assertEqual(D(r['snapshot_floor_before_settlement']), D('-10.026'))
        self.assertIsNone(r['realized_pnl']); self.assertFalse(r['payout_credited'])

    def test_partial_fok_keeps_facts_and_blocks(self):
        self.register(); self.j.prepare('prepare', 'pair', self.p['legs'])
        self.j.response('ack', 'a', 'matched', 'ex-a')
        self.assertTrue(self.j.trade('partial', 'a', 'trade-a', 'CONFIRMED', token='yes',
            exchange_id='ex-a', quantity='7', gross='4.76', fee='.005')['ok'])
        self.assertEqual(self.j.reconcile('partial-proof', synthetic_snapshot(self.j))['error'], 'partial_fok_quarantine')
        r = confirmed_position_risk(self.j, 'pair')
        self.assertEqual(r['status'], 'unpaired'); self.assertTrue(r['account_blocked'])
        self.assertEqual(D(r['residual_shares']), 7)

    def test_both_full_fills_not_redeemed_cash(self):
        self.register(); self.j.prepare('prepare', 'pair', self.p['legs'])
        for oid, token, gross in [('a', 'yes', '9.996'), ('b', 'no', '4.263')]:
            self.j.response('ack-' + oid, oid, 'matched', 'ex-' + oid)
            self.assertTrue(self.j.trade('fill-' + oid, oid, 'trade-' + oid, 'CONFIRMED', token=token,
                exchange_id='ex-' + oid, quantity='14.70', gross=gross, fee='.01')['ok'])
        self.assertEqual(confirmed_position_risk(self.j, 'pair')['status'], 'paired_partial_or_open')
        self.assertTrue(self.j.reconcile('full-proof', synthetic_snapshot(self.j))['ok'])
        r = confirmed_position_risk(self.j, 'pair')
        self.assertEqual(r['status'], 'complete_pair')
        self.assertEqual(D(r['snapshot_floor_before_settlement']), D('.401'))
        self.assertEqual(D(self.j.account()['cash']), D('5.721'))
        self.assertIsNone(r['realized_pnl']); self.assertFalse(r['payout_credited'])


if __name__ == '__main__': unittest.main()
