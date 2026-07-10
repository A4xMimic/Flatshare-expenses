"""
Imports expenses_export.csv exactly as provided (the file is never hand-edited
-- see data/expenses_export.csv, committed byte-for-byte from the assignment).

For every row we:
  1. Detect anomalies (a row can have more than one)
  2. Decide a policy (documented per-type below and in SCOPE.md/DECISIONS.md)
  3. Either:
      a) AUTO-RESOLVE: apply a deterministic, reversible, well-understood fix
         and create the Expense/Settlement immediately (active), OR
      b) HOLD FOR APPROVAL: do NOT create any ledger row yet. Log the
         anomaly with a proposed action and wait for a human (Meera) to
         approve or reject it via the API. Nothing that requires a judgment
         call happens silently.

FX_RATE_USD_TO_INR is a fixed, documented assumption (no live rate was
available in the source data) -- see DECISIONS.md.
"""
import csv
import json
from datetime import datetime

from .models import User, Group, GroupMembership, Expense, ExpenseSplit, Settlement, ImportBatch, ImportAnomaly
from . import split_engine

FX_RATE_USD_TO_INR = 83.50  # fixed assumption, documented in DECISIONS.md

KNOWN_FIRST_NAMES = {"aisha": "Aisha", "rohan": "Rohan", "priya": "Priya",
                     "meera": "Meera", "dev": "Dev", "sam": "Sam"}

EXPECTED_DATE_MIN = datetime(2026, 2, 1)
EXPECTED_DATE_MAX = datetime(2026, 4, 30)
IMPLAUSIBLE_YEAR_MIN = 2025
IMPLAUSIBLE_YEAR_MAX = 2027


def normalize_name(raw: str):
    """Returns (canonical_name_or_None, was_flagged: bool, is_guest_hint: dict|None)"""
    if raw is None or str(raw).strip() == "":
        return None, True, None
    cleaned = str(raw).strip()
    key = cleaned.lower()

    # guest pattern: "Dev's friend Kabir" -> guest "Kabir", hosted by "Dev"
    if "friend" in key:
        parts = cleaned.split()
        guest_name = parts[-1]
        host_token = key.split("'")[0].split()[0]
        host = KNOWN_FIRST_NAMES.get(host_token)
        return guest_name, True, {"guest": True, "hosted_by": host}

    if key in KNOWN_FIRST_NAMES:
        canonical = KNOWN_FIRST_NAMES[key]
        return canonical, (cleaned != canonical), None

    first_token = key.split()[0] if key.split() else key
    if first_token in KNOWN_FIRST_NAMES:
        return KNOWN_FIRST_NAMES[first_token], True, None

    return cleaned, True, None  # totally unrecognized name


def parse_semicolon_list(raw: str):
    if not raw:
        return []
    return [p.strip() for p in str(raw).split(";") if p.strip()]


def parse_semicolon_kv(raw: str):
    """'Rohan 700; Priya 400' -> {'Rohan': 700.0, 'Priya': 400.0}
       'Aisha 30%; Rohan 30%' -> {'Aisha': 30.0, 'Rohan': 30.0}"""
    result = {}
    for part in parse_semicolon_list(raw):
        tokens = part.split()
        if len(tokens) < 2:
            continue
        value_token = tokens[-1].replace("%", "")
        name = " ".join(tokens[:-1])
        try:
            result[name] = float(value_token)
        except ValueError:
            continue
    return result


def get_or_create_user(db, cache: dict, canonical_name: str, is_guest=False, username_hint=None):
    key = username_hint or canonical_name.lower()
    if key in cache:
        return cache[key]
    user = db.query(User).filter(User.username == key).first()
    if not user:
        user = User(username=key, display_name=canonical_name, password_hash=None, is_guest=is_guest)
        db.add(user)
        db.flush()
    cache[key] = user
    return user


def is_active_member(db, group_id, user_id, at_date) -> bool:
    memberships = db.query(GroupMembership).filter(
        GroupMembership.group_id == group_id, GroupMembership.user_id == user_id
    ).all()
    for m in memberships:
        if m.joined_at <= at_date and (m.left_at is None or at_date <= m.left_at):
            return True
    return False


def seed_default_group(db, owner_username="aisha") -> Group:
    """Recreates the real membership timeline described in the assignment
    brief. In a live product this comes from the 'manage groups' UI
    (requirement #2); we seed it here because we're importing HISTORY, not
    starting a group from scratch."""
    cache = {}
    aisha = get_or_create_user(db, cache, "Aisha")
    aisha.password_hash = aisha.password_hash  # no-op, keep explicit
    rohan = get_or_create_user(db, cache, "Rohan")
    priya = get_or_create_user(db, cache, "Priya")
    meera = get_or_create_user(db, cache, "Meera")
    dev = get_or_create_user(db, cache, "Dev")
    sam = get_or_create_user(db, cache, "Sam")
    db.flush()

    group = db.query(Group).filter(Group.name == "The Flatmates").first()
    if group:
        return group
    group = Group(name="The Flatmates", created_by=aisha.id)
    db.add(group)
    db.flush()

    windows = [
        (aisha, datetime(2026, 2, 1), None),
        (rohan, datetime(2026, 2, 1), None),
        (priya, datetime(2026, 2, 1), None),
        (meera, datetime(2026, 2, 1), datetime(2026, 3, 31)),
        (dev, datetime(2026, 2, 8), datetime(2026, 2, 9)),      # weekend visit
        (dev, datetime(2026, 3, 8), datetime(2026, 3, 12)),      # Goa trip
        (sam, datetime(2026, 4, 8), None),                       # moved in mid-April
    ]
    for user, joined, left in windows:
        db.add(GroupMembership(group_id=group.id, user_id=user.id, joined_at=joined, left_at=left))
    db.commit()
    return group


def import_csv(db, group_id: int, filepath: str, imported_by_user_id: int) -> dict:
    batch = ImportBatch(group_id=group_id, filename=filepath.split("/")[-1], imported_by=imported_by_user_id)
    db.add(batch)
    db.flush()

    user_cache = {}
    # preload existing users into cache by username
    for u in db.query(User).all():
        user_cache[u.username] = u

    active_expenses_seen = []  # for duplicate detection: (date, payer_id, amount, currency, desc_normalized)

    def log_anomaly(row_num, raw_row, types, description, policy, status="auto_resolved", linked_expense_id=None):
        a = ImportAnomaly(
            batch_id=batch.id, row_number=row_num, raw_row_json=json.dumps(raw_row),
            anomaly_types=",".join(types), description=description, policy_applied=policy,
            resolution_status=status, linked_expense_id=linked_expense_id,
        )
        db.add(a)
        db.flush()
        return a

    def desc_key(desc):
        return "".join(ch for ch in desc.lower() if ch.isalnum())

    STOPWORDS = {"at", "the", "of", "for", "-", "a", "an"}

    def sig_tokens(desc):
        raw = desc.lower().replace("-", " ")
        return {w for w in raw.split() if w not in STOPWORDS}

    with open(filepath, newline="") as f:
        reader = csv.DictReader(f)
        for row_num, row in enumerate(reader, start=1):
            anomaly_types = []
            notes_parts = []
            raw_row = dict(row)

            # ---- date ----
            date_str = row["date"].strip()
            try:
                exp_date = datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                exp_date = datetime.strptime(date_str[:10], "%Y-%m-%d")

            if exp_date.year < IMPLAUSIBLE_YEAR_MIN or exp_date.year > IMPLAUSIBLE_YEAR_MAX:
                anomaly_types.append("implausible_date")
                log_anomaly(
                    row_num, raw_row, ["implausible_date"],
                    f"Row {row_num} ('{row['description']}') has date {date_str}, which is outside any "
                    f"plausible range for this group's history (Feb-Apr 2026). Likely a typo'd year.",
                    "Held for manual approval. Not imported until a human supplies/confirms the correct date "
                    "via the anomaly-approval endpoint (with a date override).",
                    status="pending_approval",
                )
                continue  # cannot safely process the rest of this row without a real date
            elif not (EXPECTED_DATE_MIN <= exp_date <= EXPECTED_DATE_MAX):
                anomaly_types.append("date_outside_expected_range")
                notes_parts.append(
                    f"Date {exp_date.date()} is outside the Feb-Apr 2026 window most other rows fall in "
                    f"(source note flagged this as an ambiguous day/month format). Kept as parsed since it "
                    f"is still a plausible calendar date; flagged for human confirmation, not blocked."
                )

            # ---- payer ----
            payer_raw = row["paid_by"]
            payer_name, payer_flagged, payer_guest_hint = normalize_name(payer_raw)
            payer = None
            if payer_name is None:
                anomaly_types.append("missing_payer")
                log_anomaly(
                    row_num, raw_row, ["missing_payer"],
                    f"Row {row_num} ('{row['description']}') has no payer at all.",
                    "Held for manual approval -- guessing a payer would misattribute money. A human must "
                    "supply the correct payer before this counts toward any balance.",
                    status="pending_approval",
                )
                continue
            else:
                if payer_flagged:
                    anomaly_types.append("name_normalized")
                    notes_parts.append(f"Payer '{payer_raw}' normalized to '{payer_name}'.")
                payer = get_or_create_user(db, user_cache, payer_name)

            # ---- currency & amount ----
            amount_raw = float(row["amount"])
            currency = (row["currency"] or "").strip().upper()
            if not currency:
                anomaly_types.append("missing_currency")
                notes_parts.append("Currency missing; defaulted to INR (group's home currency).")
                currency = "INR"
            fx_rate = FX_RATE_USD_TO_INR if currency == "USD" else 1.0
            if currency == "USD":
                anomaly_types.append("foreign_currency")
                notes_parts.append(
                    f"Amount given in USD (${amount_raw}); converted at a fixed documented rate of "
                    f"1 USD = {FX_RATE_USD_TO_INR} INR (see DECISIONS.md)."
                )
            amount_inr_raw = round(amount_raw * fx_rate, 2)

            is_void = False
            if amount_inr_raw < 0:
                anomaly_types.append("negative_amount")
                notes_parts.append(
                    f"Amount is negative ({amount_raw} {currency}); treated as a legitimate refund/credit "
                    f"(e.g. a cancelled booking), not an error -- it reduces the payer's credit and reduces "
                    f"each participant's share proportionally rather than being rejected (see DECISIONS.md)."
                )
            if amount_inr_raw == 0:
                anomaly_types.append("zero_amount")
                notes_parts.append("Amount is 0 (note says 'counted twice earlier, fixing later'). "
                                    "Kept as a void record for audit trail; no balance impact.")
                is_void = True
            elif abs(amount_raw - round(amount_raw, 2)) > 1e-9:
                anomaly_types.append("sub_paisa_precision")
                notes_parts.append(f"Original amount {amount_raw} has sub-paisa precision; rounded to "
                                    f"{round(amount_raw, 2)} (standard rounding to nearest paisa).")
                amount_inr_raw = round(amount_inr_raw, 2)

            # ---- split_with / split_type / split_details ----
            split_type_raw = (row["split_type"] or "").strip().lower()
            split_with_raw = parse_semicolon_list(row["split_with"])
            split_details_raw = parse_semicolon_kv(row["split_details"])

            resolved_participants = []  # list of (canonical_name, is_guest, guest_host)
            unknown_participant = False
            for token in split_with_raw:
                name, flagged, guest_hint = normalize_name(token)
                if guest_hint and guest_hint.get("guest"):
                    resolved_participants.append((name, True, guest_hint.get("hosted_by")))
                    anomaly_types.append("guest_participant")
                elif name and name in KNOWN_FIRST_NAMES.values():
                    resolved_participants.append((name, False, None))
                    if flagged:
                        anomaly_types.append("name_normalized")
                else:
                    unknown_participant = True
                    resolved_participants.append((token, False, None))

            # settlement heuristic: no split_type at all, OR exactly one non-payer recipient
            single_recipient = (
                len(resolved_participants) == 1 and resolved_participants[0][0] != payer.display_name
            )
            if split_type_raw == "" or single_recipient:
                anomaly_types.append("settlement_mislabeled_as_expense")
                recipient_name = resolved_participants[0][0] if resolved_participants else "(unknown)"
                log_anomaly(
                    row_num, raw_row, list(set(anomaly_types)),
                    f"Row {row_num} ('{row['description']}') looks like a direct payment from "
                    f"{payer.display_name} to {recipient_name}, not a shared expense "
                    f"(split_type={row['split_type'] or 'blank'!r}, recipients={resolved_participants}).",
                    "Held for manual approval. Proposed action: record as a Settlement "
                    f"({payer.display_name} -> {recipient_name}, \u20b9{amount_inr_raw}) instead of an expense.",
                    status="pending_approval",
                )
                continue

            # exclude departed/not-yet-joined members from the split, based on ACTUAL membership
            # windows rather than trusting the raw split_with column (Sam's whole complaint)
            valid_participants = []
            excluded_stale = []
            for name, is_guest, host in resolved_participants:
                if is_guest:
                    valid_participants.append((name, True, host))
                    continue
                u = get_or_create_user(db, user_cache, name)
                if is_active_member(db, group_id, u.id, exp_date):
                    valid_participants.append((name, False, None))
                else:
                    excluded_stale.append(name)
            if excluded_stale:
                anomaly_types.append("stale_member_in_split")
                notes_parts.append(
                    f"{', '.join(excluded_stale)} listed in split_with but not an active group member on "
                    f"{exp_date.date()}; excluded from this split and their share redistributed among "
                    f"actual active participants."
                )
                if not valid_participants:
                    log_anomaly(
                        row_num, raw_row, list(set(anomaly_types + ["missing_payer"])),
                        f"Row {row_num}: after excluding non-members, no valid participants remain.",
                        "Held for manual approval.", status="pending_approval",
                    )
                    continue

            if unknown_participant:
                anomaly_types.append("unknown_participant")

            # ---- resolve to user rows & compute shares ----
            participant_users = []
            guest_users = []
            for name, is_guest, host in valid_participants:
                u = get_or_create_user(db, user_cache, name, is_guest=is_guest)
                if is_guest:
                    guest_users.append(u)
                else:
                    participant_users.append(u)
            all_split_users = participant_users + guest_users
            participant_ids = [u.id for u in all_split_users]

            if split_type_raw == "equal":
                shares = split_engine.equal_split(amount_inr_raw, participant_ids, payer.id)
            elif split_type_raw == "unequal":
                raw_map = {}
                for name, val in split_details_raw.items():
                    n, _, _ = normalize_name(name)
                    u = get_or_create_user(db, user_cache, n) if n else None
                    if u:
                        raw_map[u.id] = val
                total_given = sum(raw_map.values())
                if abs(total_given - amount_inr_raw) > 0.5:
                    anomaly_types.append("unequal_mismatch")
                    notes_parts.append(
                        f"Unequal split amounts sum to {total_given}, expense total is {amount_inr_raw}."
                    )
                shares = split_engine.unequal_split(amount_inr_raw, raw_map, payer.id)
            elif split_type_raw == "percentage":
                raw_map = {}
                for name, val in split_details_raw.items():
                    n, _, _ = normalize_name(name)
                    u = get_or_create_user(db, user_cache, n) if n else None
                    if u:
                        raw_map[u.id] = val
                total_pct = sum(raw_map.values())
                if abs(total_pct - 100.0) > 0.01:
                    anomaly_types.append("percentage_mismatch")
                    notes_parts.append(
                        f"Percentages summed to {total_pct}% instead of 100%; normalized proportionally "
                        f"so shares still add up to the full expense amount."
                    )
                shares = split_engine.percentage_split(amount_inr_raw, raw_map, payer.id, normalize=True)
            elif split_type_raw == "share":
                raw_map = {}
                for name, val in split_details_raw.items():
                    n, _, _ = normalize_name(name)
                    u = get_or_create_user(db, user_cache, n) if n else None
                    if u:
                        raw_map[u.id] = val
                shares = split_engine.share_split(amount_inr_raw, raw_map, payer.id)
            else:
                anomaly_types.append("unsupported_split_type")
                log_anomaly(
                    row_num, raw_row, anomaly_types,
                    f"Row {row_num} has an unrecognized split_type '{split_type_raw}'.",
                    "Held for manual approval.", status="pending_approval",
                )
                continue

            if split_details_raw and split_type_raw == "equal" and any(
                normalize_name(n)[0] for n in split_details_raw.keys()
            ):
                anomaly_types.append("split_type_details_conflict")
                notes_parts.append(
                    "split_details were provided even though split_type is 'equal'; split_type was treated "
                    "as authoritative and split_details ignored (see DECISIONS.md)."
                )

            # ---- duplicate detection ----
            # Two shapes of duplicate we need to catch (both appear in the real data):
            #  1. Same payer, same date, same amount/description -- an exact re-entry.
            #  2. DIFFERENT payer, same date, overlapping participants, near-identical
            #     description ("Dinner at Thalassa" / "Thalassa dinner") -- two flatmates
            #     each logged the same real-world event with a different amount.
            participant_names_now = {p[0] for p in resolved_participants}
            tokens_now = sig_tokens(row["description"])
            dkey = (exp_date.date(), payer.id, round(amount_inr_raw, 2), desc_key(row["description"]),
                    tokens_now, participant_names_now)
            fuzzy_match = None
            for prev in active_expenses_seen:
                prev_date, prev_payer, prev_amount, prev_desckey, prev_tokens, prev_participants = prev
                if prev_date != dkey[0]:
                    continue
                same_payer_exact = prev_payer == dkey[1] and (prev_amount == dkey[2] or prev_desckey == dkey[3])
                token_overlap = len(prev_tokens & tokens_now) / max(1, min(len(prev_tokens), len(tokens_now)))
                participant_overlap = len(prev_participants & participant_names_now) >= 2
                cross_payer_same_event = token_overlap >= 0.5 and participant_overlap
                if same_payer_exact or cross_payer_same_event:
                    fuzzy_match = prev
                    break
            if fuzzy_match:
                anomaly_types.append("duplicate_candidate")
                log_anomaly(
                    row_num, raw_row, list(set(anomaly_types)),
                    f"Row {row_num} ('{row['description']}', \u20b9{amount_inr_raw}) looks like a duplicate "
                    f"of an already-imported expense on {exp_date.date()} paid by {payer.display_name} "
                    f"(possibly logged twice by different flatmates, e.g. with a different amount).",
                    "Held for manual approval -- not merged or discarded automatically. Approve to reject "
                    "this row as a duplicate, or reject the anomaly to keep both as separate real expenses.",
                    status="pending_approval",
                )
                continue
            active_expenses_seen.append(dkey)

            # ---- create the expense ----
            expense = Expense(
                group_id=group_id, description=row["description"], expense_date=exp_date,
                paid_by_id=payer.id, original_amount=amount_raw, original_currency=currency,
                fx_rate_to_inr=fx_rate, amount_inr=amount_inr_raw, split_type=split_type_raw,
                notes=(row.get("notes") or ""), status="void" if is_void else "active", source="import",
            )
            db.add(expense)
            db.flush()
            for u in all_split_users:
                db.add(ExpenseSplit(
                    expense_id=expense.id, user_id=u.id,
                    raw_input_value=split_details_raw.get(u.display_name),
                    share_amount_inr=shares.get(u.id, 0.0),
                ))
            db.flush()

            description = "; ".join(notes_parts) if notes_parts else f"Row {row_num} imported cleanly."
            log_anomaly(
                row_num, raw_row, list(set(anomaly_types)) or ["none"],
                description, "Auto-resolved using documented policy; expense created and active."
                if anomaly_types else "No anomaly.",
                status="auto_resolved",
                linked_expense_id=expense.id,
            )

    db.commit()
    total_anomalies = db.query(ImportAnomaly).filter(
        ImportAnomaly.batch_id == batch.id, ImportAnomaly.anomaly_types != "none"
    ).count()
    batch.total_rows = row_num
    batch.anomaly_count = total_anomalies
    db.commit()
    return {"batch_id": batch.id, "total_rows": row_num, "anomaly_count": total_anomalies}
