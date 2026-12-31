from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import json
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from boxoffice_resolution import resolve_yes


def market(**patch):
    m=dict(conditionId='ours',closed=True,umaResolutionStatus='resolved',outcomes='["Yes","No"]',outcomePrices='["1","0"]')
    m.update(patch);return m


class ResolverTests(unittest.TestCase):
    def test_yes_control(self):self.assertEqual(resolve_yes('ours',[market()])['yes_payout'],'1')
    def test_foreign_only_and_duplicate_rejected(self):
        for rows in ([market(conditionId='foreign')],[market(),market()]):
            with self.assertRaisesRegex(ValueError,'unique_condition'):resolve_yes('ours',rows)
    def test_matching_market_can_follow_foreign_first(self):
        self.assertEqual(resolve_yes('ours',[market(conditionId='foreign'),market(outcomePrices='["0","1"]')])['yes_payout'],'0')
    def test_closed_disputed_and_unresolved_rejected(self):
        for m in (market(umaResolutionStatus='disputed'),market(closed=False),market(umaResolutionStatus=None)):
            with self.assertRaisesRegex(ValueError,'final_resolved'):resolve_yes('ours',[m])
    def test_reversed_outcomes_produce_loss_not_win(self):
        result=resolve_yes('ours',[market(outcomes='["No","Yes"]')])
        self.assertEqual(10*Decimal(result['yes_payout'])-Decimal('5')-Decimal('.1'),Decimal('-5.1'))
    def test_ambiguous_prices_names_nan_and_boolean_rejected(self):
        for patch in (dict(outcomePrices='[".5",".5"]'),dict(outcomePrices='[".99",".01"]'),
            dict(outcomes='["Yes","Yes"]'),dict(outcomePrices='["NaN","0"]'),dict(outcomePrices=[True,False])):
            with self.assertRaises(ValueError):resolve_yes('ours',[market(**patch)])
    def test_four_saved_resolutions_and_pnl_unchanged(self):
        path=Path(__file__).resolve().parents[1]/'reports/2026-11-17/boxoffice_evidence.json'
        entries=json.loads(path.read_text(encoding='utf8'))['entries'];self.assertEqual(len(entries),4)
        total=Decimal(0)
        for row in entries:
            b=row['bet'];r=resolve_yes(b['cond'],row['primary']['response'])
            pnl=Decimal(str(b['shares']))*Decimal(r['yes_payout'])-Decimal(str(b['cost']))-Decimal(str(b['fee']))
            self.assertLess(abs(pnl-Decimal(str(b['pnl']))),Decimal('.00000001'));total+=pnl
        self.assertLess(abs(total-Decimal('7.95924018835518')),Decimal('.00000001'))


if __name__=='__main__':unittest.main()
