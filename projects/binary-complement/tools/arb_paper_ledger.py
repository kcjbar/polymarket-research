"""Same-venue counterfactual paper ledger. No signing, sending or network code.

Injected fills and redemption receipts are scenarios, never market observations.
Money/quantities are Decimal strings; state and event idempotency commit together.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json
import sqlite3
from joint_buy_cost import bound as joint_buy_bound

D = lambda value: Decimal(str(value))
TERMINAL = {'filled', 'cancelled', 'rejected'}


def encoded(value):
    return json.dumps(value, sort_keys=True, default=str)


def fee(quantity, price, rate):
    return (quantity * rate * price * (1 - price)).quantize(D('.00001'), rounding=ROUND_HALF_UP)


def consume(levels, quantity, rate, limit=None, *, count_fee_charges=False):
    """Consume a saved book; caller's SQLite transaction rolls back on short depth."""
    left, gross, charged, charges = quantity, D(0), D(0), 0
    for level in levels:
        price, size = map(D, level)
        if limit is not None and price > limit:
            break
        if count_fee_charges and (not price.is_finite() or not size.is_finite() or not 0<price<1 or size<0):
            raise ValueError('invalid_joint_book_level')
        take = min(left, size)
        if take:
            gross += take * price; charged += fee(take, price, rate)
            charges += int(rate != 0)
            level[1] = str(size - take); left -= take
        if left == 0:
            return (gross, charged, charges) if count_fee_charges else (gross, charged)
    raise ValueError('insufficient_saved_depth')


class PaperLedger:
    def __init__(self, path, books=None, capital='100'):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.executescript('''CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, value TEXT);
          CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, command TEXT, result TEXT);''')
        if self.db.execute('SELECT 1 FROM state').fetchone() is None:
            if books is None or D(capital) <= 0:
                raise ValueError('initial_state_missing')
            normalized = {}
            for token, book in books.items():
                normalized[token] = {side: [[str(p), str(q)] for p, q in sorted(
                    ((D(x['price']), D(x['size'])) for x in book[side]), reverse=side == 'bids')]
                    for side in ('asks', 'bids')}
            initial = dict(mode='counterfactual_paper_only', initial=str(capital), cash=str(capital),
                books=normalized, positions={}, orders={}, redemptions={}, receipts={})
            self.db.execute('INSERT INTO state VALUES(1,?)', (encoded(initial),))

    def state(self):
        return json.loads(self.db.execute('SELECT value FROM state WHERE id=1').fetchone()[0])

    @staticmethod
    def reserve(order):
        if order['state'] in TERMINAL:
            return D(0)
        if order.get('cost_policy') == 'joint_v1':
            return D(order['cost_cap']) - D(order['gross']) - D(order['fee'])
        return (D(order['qty']) - D(order['filled'])) * D(order['limit']) + D(order['fee_cap']) - D(order['fee'])

    def account(self):
        state = self.state(); reserved = sum((self.reserve(o) for o in state['orders'].values()), D(0))
        return dict(cash=state['cash'], reserved=str(reserved), available=str(D(state['cash']) - reserved), positions=state['positions'])

    @classmethod
    def basket_max_cost(cls, state, basket):
        return sum((D(o['gross']) + D(o['fee']) + cls.reserve(o)
                    for o in state['orders'].values() if o.get('basket') == basket), D(0))

    def _apply(self, event, command, change):
        payload = encoded(command)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            old = self.db.execute('SELECT command,result FROM events WHERE id=?', (event,)).fetchone()
            if old:
                if old[0] != payload:
                    raise ValueError('conflicting_event')
                self.db.commit(); return json.loads(old[1])
            state = self.state(); result = change(state)
            reserved = sum((self.reserve(o) for o in state['orders'].values()), D(0))
            if D(state['cash']) - reserved < 0 or any(D(q) < 0 for q in state['positions'].values()):
                raise ValueError('cash_or_position_invariant')
            for basket, budget in state.get('buy_budgets', {}).items():
                if self.basket_max_cost(state, basket) >= D(budget):
                    raise ValueError('basket_budget_exceeded')
            self.db.execute('UPDATE state SET value=? WHERE id=1', (encoded(state),))
            self.db.execute('INSERT INTO events VALUES(?,?,?)', (event, payload, encoded(result)))
            self.db.commit(); return result
        except BaseException:
            self.db.rollback(); raise

    def prepare(self, event, legs, *, expected_legs=2, basket=None, buy_budget=None, cost_policy='legacy'):
        def change(state):
            if cost_policy not in ('legacy','joint_v1'):
                raise ValueError('unknown_cost_policy')
            if any(o['state'] == 'unknown' for o in state['orders'].values()) or any(r['state'] == 'pending' for r in state['redemptions'].values()):
                raise ValueError('reconciliation_pending')
            if type(expected_legs) is not int or expected_legs < 1 or len(legs) != expected_legs or len({l['token'] for l in legs}) != expected_legs or len({D(l['qty']) for l in legs}) != 1:
                raise ValueError('pair_shape')
            if buy_budget is not None and (not basket or not D(buy_budget).is_finite() or D(buy_budget) <= 0):
                raise ValueError('invalid_budget_identity')
            prior = [o for o in state['orders'].values() if basket and o.get('basket') == basket]
            if prior and any(D(o['qty']) != D(legs[0]['qty']) for o in prior):
                raise ValueError('basket_quantity_changed')
            for leg in legs:
                if leg['id'] in state['orders'] or D(leg['qty']) <= 0 or not 0 < D(leg['limit']) < 1 or not 0 <= D(leg['rate']) <= 1:
                    raise ValueError('order_identity_or_number')
                locked = sum((D(o['qty']) - D(o['filled']) for o in state['orders'].values()
                    if o['token'] == leg['token'] and o['state'] not in TERMINAL), D(0))
                available = sum((D(q) for p, q in state['books'][leg['token']]['asks'] if D(p) <= D(leg['limit'])), D(0)) - locked
                if available < D(leg['qty']):
                    raise ValueError('depth_already_reserved')
                state['orders'][leg['id']] = {**leg, 'filled': '0', 'gross': '0', 'fee': '0',
                    'fee_cap': str(D(0) if D(leg['rate']) == 0 else D(leg['qty']) * D(leg['rate']) / 4 + D('.0001')), 'state': 'open'}
                order = state['orders'][leg['id']]
                # Only this method assigns the reserve policy/cap, never input leg fields.
                for key in ('cost_policy','cost_cap','fee_charge_count'):
                    order.pop(key,None)
                if cost_policy == 'joint_v1':
                    cap=leg.get('fee_charge_cap')
                    order.update(cost_policy='joint_v1',cost_cap=str(joint_buy_bound(leg['qty'],leg['limit'],leg['rate'],cap)),fee_charge_count=0)
                if basket: state['orders'][leg['id']]['basket'] = basket
            if buy_budget is not None:
                budgets = state.setdefault('buy_budgets', {})
                if basket in budgets and D(budgets[basket]) != D(buy_budget):
                    raise ValueError('basket_budget_changed')
                budgets[basket] = str(buy_budget)
            return 'prepared'
        command = ['prepare', legs]
        if expected_legs != 2 or basket is not None or buy_budget is not None:
            command.append(dict(expected_legs=expected_legs, basket=basket, buy_budget=buy_budget))
        if cost_policy != 'legacy':
            command.append(dict(cost_policy=cost_policy))
        return self._apply(event, command, change)

    def fill(self, event, order_id, quantity):
        def change(state):
            order = state['orders'][order_id]
            q = D(quantity)
            if order['state'] in TERMINAL or q <= 0 or D(order['filled']) + q > D(order['qty']):
                raise ValueError('invalid_fill')
            joint = order.get('cost_policy') == 'joint_v1'
            outcome = consume(state['books'][order['token']]['asks'], q, D(order['rate']), D(order['limit']), count_fee_charges=joint)
            gross, charged = outcome[:2]
            if joint:
                count=order['fee_charge_count']+outcome[2]
                if count>order['fee_charge_cap']:
                    raise ValueError('fee_charge_cap_exceeded')
                order['fee_charge_count']=count
            state['cash'] = str(D(state['cash']) - gross - charged)
            state['positions'][order['token']] = str(D(state['positions'].get(order['token'], 0)) + q)
            order.update(filled=str(D(order['filled']) + q), gross=str(D(order['gross']) + gross), fee=str(D(order['fee']) + charged))
            if joint:
                if D(order['gross'])+D(order['fee'])>D(order['cost_cap']):
                    raise ValueError('joint_cost_cap_exceeded')
            elif D(order['fee']) > D(order['fee_cap']): raise ValueError('fee_cap_exceeded')
            if D(order['filled']) == D(order['qty']): order['state'] = 'filled'
            elif order['state'] != 'cancel_requested': order['state'] = 'partial'
            return dict(gross=str(gross), fee=str(charged))
        return self._apply(event, ['fill', order_id, str(quantity)], change)

    def cancel_request(self, event, order_id):
        def change(state):
            order = state['orders'][order_id]
            if order['state'] in TERMINAL: raise ValueError('terminal_order')
            order['state'] = 'cancel_requested'; return 'reserve_kept'
        return self._apply(event, ['cancel_request', order_id], change)

    def cancel_ack(self, event, order_id):
        def change(state):
            order = state['orders'][order_id]
            if order['state'] not in TERMINAL: order['state'] = 'cancelled'
            return 'cancel_acknowledged'
        return self._apply(event, ['cancel_ack', order_id], change)

    def unknown(self, event, order_id):
        def change(state):
            order = state['orders'][order_id]
            if order['state'] in TERMINAL: raise ValueError('terminal_order')
            order['state'] = 'unknown'; return 'reconciliation_required'
        return self._apply(event, ['unknown', order_id], change)

    def sell(self, event, token, quantity, rate):
        def change(state):
            q = D(quantity)
            if q <= 0 or D(state['positions'].get(token, 0)) < q: raise ValueError('insufficient_position')
            if any(o['token'] == token and o['state'] not in TERMINAL for o in state['orders'].values()) or any(r['state'] == 'pending' for r in state['redemptions'].values()):
                raise ValueError('unresolved_order_or_redemption')
            gross, charged = consume(state['books'][token]['bids'], q, D(rate))
            state['cash'] = str(D(state['cash']) + gross - charged)
            state['positions'][token] = str(D(state['positions'][token]) - q)
            return dict(gross=str(gross), fee=str(charged))
        return self._apply(event, ['sell', token, str(quantity), str(rate)], change)

    def redemption_request(self, event, operation, payouts, cost):
        def change(state):
            if cost is None or D(cost) < 0: raise ValueError('unknown_redemption_cost')
            if operation in state['redemptions']: raise ValueError('operation_exists')
            if any(o['state'] not in TERMINAL for o in state['orders'].values()) or any(r['state'] == 'pending' for r in state['redemptions'].values()):
                raise ValueError('reconciliation_pending')
            if set(payouts) != set(state['positions']) or any(D(p) not in (D(0), D('.5'), D(1)) for p in payouts.values()):
                raise ValueError('payout_shape')
            amount = sum((D(q) * D(payouts[t]) for t, q in state['positions'].items()), D(0))
            state['redemptions'][operation] = dict(state='pending', positions=deepcopy(state['positions']),
                payouts=payouts, amount=str(amount), cost=str(cost))
            return 'submitted_not_credited'
        return self._apply(event, ['redemption_request', operation, payouts, cost], change)

    def redemption_confirm(self, event, operation, receipt):
        def change(state):
            r = state['redemptions'][operation]
            if receipt in state['receipts']:
                if state['receipts'][receipt] != operation: raise ValueError('receipt_conflict')
                return 'duplicate_receipt'
            if r['state'] != 'pending' or state['positions'] != r['positions']: raise ValueError('redemption_conflict')
            state['cash'] = str(D(state['cash']) + D(r['amount']) - D(r['cost']))
            state['positions'] = {t: '0' for t in state['positions']}
            r['state'] = 'confirmed'; state['receipts'][receipt] = operation
            return 'simulated_credit_once'
        return self._apply(event, ['redemption_confirm', operation, receipt], change)
