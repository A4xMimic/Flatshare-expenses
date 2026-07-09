"""
Balance engine.

Two layers, deliberately kept separate (see DECISIONS.md - "ledger vs
simplified debts"):

1. RAW LEDGER (get_user_ledger): every expense/settlement contribution that
   adds up to a person's net balance, each one pointing back at a real row.
   This is what answers Rohan directly: "if you say I owe 2,300, show me
   the expenses." The numbers here always sum exactly to net balance.

2. SIMPLIFIED SETTLE-UP (simplify_debts): a minimum-transaction "who pays
   whom" suggestion computed FROM the net balances, for Aisha ("one number,
   done"). It is presented as a suggestion, never as the source of truth,
   because it invents payment pairings that never happened historically.

Only status == 'active' expenses and settlements count. pending_review /
duplicate_rejected / void rows are excluded on purpose.
"""
from .models import Expense, ExpenseSplit, Settlement, User


def get_group_net_balances(db, group_id: int) -> dict:
    """Returns {user_id: net_balance_inr}. Positive = group owes them money.
    Negative = they owe the group money."""
    balances = {}

    expenses = db.query(Expense).filter(Expense.group_id == group_id, Expense.status == "active").all()
    for exp in expenses:
        if exp.paid_by_id is not None:
            balances[exp.paid_by_id] = balances.get(exp.paid_by_id, 0.0) + exp.amount_inr
        for split in exp.splits:
            balances[split.user_id] = balances.get(split.user_id, 0.0) - split.share_amount_inr

    settlements = db.query(Settlement).filter(Settlement.group_id == group_id).all()
    for s in settlements:
        balances[s.paid_by_id] = balances.get(s.paid_by_id, 0.0) + s.amount_inr
        balances[s.paid_to_id] = balances.get(s.paid_to_id, 0.0) - s.amount_inr

    return {uid: round(v, 2) for uid, v in balances.items()}


def get_user_ledger(db, group_id: int, user_id: int) -> list:
    """Every line item behind one person's balance. Sum of 'signed_amount'
    across this list always equals get_group_net_balances()[user_id]."""
    ledger = []

    paid_expenses = (
        db.query(Expense)
        .filter(Expense.group_id == group_id, Expense.status == "active", Expense.paid_by_id == user_id)
        .all()
    )
    for exp in paid_expenses:
        ledger.append({
            "type": "expense_paid",
            "expense_id": exp.id,
            "description": exp.description,
            "date": exp.expense_date.isoformat(),
            "signed_amount": round(exp.amount_inr, 2),
            "explanation": f"You paid \u20b9{exp.amount_inr:.2f} for '{exp.description}' (fronted the full amount)",
        })

    my_splits = (
        db.query(ExpenseSplit)
        .join(Expense, ExpenseSplit.expense_id == Expense.id)
        .filter(Expense.group_id == group_id, Expense.status == "active", ExpenseSplit.user_id == user_id)
        .all()
    )
    for split in my_splits:
        exp = split.expense
        payer = db.query(User).get(exp.paid_by_id) if exp.paid_by_id else None
        payer_name = payer.display_name if payer else "(unknown payer)"
        ledger.append({
            "type": "expense_share",
            "expense_id": exp.id,
            "description": exp.description,
            "date": exp.expense_date.isoformat(),
            "signed_amount": round(-split.share_amount_inr, 2),
            "explanation": (
                f"Your share of '{exp.description}' ({exp.split_type} split) was "
                f"\u20b9{split.share_amount_inr:.2f}, paid by {payer_name}"
            ),
        })

    settlements = (
        db.query(Settlement)
        .filter(Settlement.group_id == group_id)
        .filter((Settlement.paid_by_id == user_id) | (Settlement.paid_to_id == user_id))
        .all()
    )
    for s in settlements:
        payer = db.query(User).get(s.paid_by_id)
        payee = db.query(User).get(s.paid_to_id)
        if s.paid_by_id == user_id:
            ledger.append({
                "type": "settlement_paid",
                "settlement_id": s.id,
                "description": f"Payment to {payee.display_name}",
                "date": s.settled_at.isoformat(),
                "signed_amount": round(s.amount_inr, 2),
                "explanation": f"You paid {payee.display_name} \u20b9{s.amount_inr:.2f}",
            })
        else:
            ledger.append({
                "type": "settlement_received",
                "settlement_id": s.id,
                "description": f"Payment from {payer.display_name}",
                "date": s.settled_at.isoformat(),
                "signed_amount": round(-s.amount_inr, 2),
                "explanation": f"{payer.display_name} paid you \u20b9{s.amount_inr:.2f}",
            })

    ledger.sort(key=lambda x: x["date"])
    return ledger


def simplify_debts(net_balances: dict) -> list:
    """Greedy min-cash-flow settle-up suggestion. Not a source of truth --
    see module docstring."""
    creditors = [[uid, bal] for uid, bal in net_balances.items() if bal > 0.01]
    debtors = [[uid, -bal] for uid, bal in net_balances.items() if bal < -0.01]
    creditors.sort(key=lambda x: -x[1])
    debtors.sort(key=lambda x: -x[1])

    transactions = []
    i, j = 0, 0
    while i < len(debtors) and j < len(creditors):
        debtor_id, debt_amt = debtors[i]
        creditor_id, credit_amt = creditors[j]
        amount = round(min(debt_amt, credit_amt), 2)
        if amount > 0.01:
            transactions.append({"from_user_id": debtor_id, "to_user_id": creditor_id, "amount": amount})
        debtors[i][1] -= amount
        creditors[j][1] -= amount
        if debtors[i][1] <= 0.01:
            i += 1
        if creditors[j][1] <= 0.01:
            j += 1
    return transactions
