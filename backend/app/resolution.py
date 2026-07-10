"""
Resolution workflow for anomalies with resolution_status == 'pending_approval'.

Nothing that was held back gets created until a human calls approve() (with
optional overrides where a correction had to be supplied, e.g. the real
date behind a typo'd year) or reject() (discard permanently, keep the audit
trail row for history).

This intentionally handles the four pending-approval shapes that actually
occur in expenses_export.csv (settlement-mislabeled-as-expense, implausible
date, missing payer, duplicate candidate) rather than recursively re-running
the entire import pipeline for arbitrary future anomaly types -- see
DECISIONS.md ("why resolution.py is a simplified second pass").
"""
import json
from datetime import datetime

from .models import Expense, ExpenseSplit, Settlement, ImportAnomaly, ImportBatch
from .importer import normalize_name, parse_semicolon_list, get_or_create_user, FX_RATE_USD_TO_INR
from . import split_engine


def approve_anomaly(db, anomaly_id: int, group_id: int, resolved_by_user_id: int, overrides: dict = None):
    overrides = overrides or {}
    anomaly = db.query(ImportAnomaly).get(anomaly_id)
    if not anomaly or anomaly.resolution_status != "pending_approval":
        raise ValueError("Anomaly not found or not pending approval")

    row = json.loads(anomaly.raw_row_json)
    types = anomaly.anomaly_types.split(",")
    user_cache = {}

    payer_name, _, _ = normalize_name(overrides.get("payer_name") or row.get("paid_by"))
    payer = get_or_create_user(db, user_cache, payer_name) if payer_name else None

    amount_raw = float(overrides.get("amount") or row.get("amount"))
    currency = (overrides.get("currency") or row.get("currency") or "INR").strip().upper()
    fx_rate = FX_RATE_USD_TO_INR if currency == "USD" else 1.0
    amount_inr = round(amount_raw * fx_rate, 2)

    linked_expense_id = None

    if "settlement_mislabeled_as_expense" in types:
        recipient_name = overrides.get("recipient_name")
        if not recipient_name:
            tokens = parse_semicolon_list(row.get("split_with"))
            recipient_name, _, _ = normalize_name(tokens[0]) if tokens else (None, None, None)
        recipient = get_or_create_user(db, user_cache, recipient_name)
        settlement = Settlement(
            group_id=group_id, paid_by_id=payer.id, paid_to_id=recipient.id, amount_inr=amount_inr,
            settled_at=_parse_date(overrides.get("corrected_date") or row.get("date")),
            notes=f"Reclassified from expense row: {row.get('description')}", source="import",
        )
        db.add(settlement)
        db.flush()
        anomaly.resolution_status = "approved"

    elif "duplicate_candidate" in types:
        # Approving a duplicate candidate CONFIRMS it is a duplicate -> we do not create it.
        anomaly.resolution_status = "approved"  # approved = confirmed duplicate, stays excluded

    else:
        # implausible_date / missing_payer / other single-expense corrections:
        # rebuild as a normal expense using overrides to fill the gap.
        exp_date = _parse_date(overrides.get("corrected_date") or row.get("date"))
        split_type = (row.get("split_type") or "equal").strip().lower() or "equal"
        participants = []
        for token in parse_semicolon_list(row.get("split_with")):
            name, _, guest_hint = normalize_name(token)
            if name:
                u = get_or_create_user(db, user_cache, name, is_guest=bool(guest_hint and guest_hint.get("guest")))
                participants.append(u)
        if not participants and overrides.get("participant_names"):
            for name in overrides["participant_names"]:
                participants.append(get_or_create_user(db, user_cache, name))

        participant_ids = [u.id for u in participants]
        shares = split_engine.equal_split(amount_inr, participant_ids, payer.id)

        expense = Expense(
            group_id=group_id, description=row.get("description"), expense_date=exp_date,
            paid_by_id=payer.id, original_amount=amount_raw, original_currency=currency,
            fx_rate_to_inr=fx_rate, amount_inr=amount_inr, split_type=split_type,
            notes=f"(Resolved from held-back import row) {row.get('notes') or ''}",
            status="active", source="import",
        )
        db.add(expense)
        db.flush()
        for u in participants:
            db.add(ExpenseSplit(expense_id=expense.id, user_id=u.id, share_amount_inr=shares.get(u.id, 0.0)))
        db.flush()
        linked_expense_id = expense.id
        anomaly.resolution_status = "approved"

    anomaly.resolved_by = resolved_by_user_id
    anomaly.resolved_at = datetime.utcnow()
    anomaly.linked_expense_id = linked_expense_id
    db.commit()
    return anomaly


def reject_anomaly(db, anomaly_id: int, resolved_by_user_id: int):
    """Reject = human says 'the importer's suspicion was wrong'.
    For a duplicate_candidate this means: no, it really was two separate
    charges -> we go back and create it as a normal expense after all."""
    anomaly = db.query(ImportAnomaly).get(anomaly_id)
    if not anomaly or anomaly.resolution_status != "pending_approval":
        raise ValueError("Anomaly not found or not pending approval")

    types = anomaly.anomaly_types.split(",")
    if "duplicate_candidate" in types:
        row = json.loads(anomaly.raw_row_json)
        user_cache = {}
        payer_name, _, _ = normalize_name(row.get("paid_by"))
        payer = get_or_create_user(db, user_cache, payer_name)
        amount_raw = float(row.get("amount"))
        currency = (row.get("currency") or "INR").strip().upper()
        fx_rate = FX_RATE_USD_TO_INR if currency == "USD" else 1.0
        amount_inr = round(amount_raw * fx_rate, 2)
        exp_date = _parse_date(row.get("date"))
        participants = []
        for token in parse_semicolon_list(row.get("split_with")):
            name, _, _ = normalize_name(token)
            if name:
                participants.append(get_or_create_user(db, user_cache, name))
        shares = split_engine.equal_split(amount_inr, [u.id for u in participants], payer.id)
        batch = db.query(ImportBatch).get(anomaly.batch_id)
        expense = Expense(
            group_id=batch.group_id,
            description=row.get("description"), expense_date=exp_date, paid_by_id=payer.id,
            original_amount=amount_raw, original_currency=currency, fx_rate_to_inr=fx_rate,
            amount_inr=amount_inr, split_type="equal",
            notes="(Kept as a separate real expense after human review)", status="active", source="import",
        )
        db.add(expense)
        db.flush()
        for u in participants:
            db.add(ExpenseSplit(expense_id=expense.id, user_id=u.id, share_amount_inr=shares.get(u.id, 0.0)))
        anomaly.linked_expense_id = expense.id

    anomaly.resolution_status = "rejected"
    anomaly.resolved_by = resolved_by_user_id
    anomaly.resolved_at = datetime.utcnow()
    db.commit()
    return anomaly


def _parse_date(date_str: str) -> datetime:
    date_str = date_str.strip()
    try:
        return datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return datetime.strptime(date_str[:10], "%Y-%m-%d")
