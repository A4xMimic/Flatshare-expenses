"""
Turns (split_type, participants, raw inputs, total amount) into exact
per-person INR shares that always sum to the total to the paisa.

Rounding policy (documented in DECISIONS.md): when division leaves a
leftover paisa or two, the remainder is added to the PAYER's own share if
they are a participant, else to the first participant in the list. This
mirrors what Splitwise/most consumer apps do and means "who gets the
leftover paisa" is never silently different expense to expense.
"""


def _distribute_remainder(shares: dict, total_inr: float, payer_id):
    """shares: {user_id: float}. Adjusts so sum(shares) == total_inr exactly
    (to 2dp), assigning the rounding remainder to the payer if present."""
    rounded = {uid: round(v, 2) for uid, v in shares.items()}
    diff = round(total_inr - sum(rounded.values()), 2)
    if abs(diff) >= 0.01:
        target = payer_id if payer_id in rounded else next(iter(rounded))
        rounded[target] = round(rounded[target] + diff, 2)
    return rounded


def equal_split(total_inr: float, participant_ids: list, payer_id=None) -> dict:
    n = len(participant_ids)
    if n == 0:
        return {}
    per_head = total_inr / n
    shares = {uid: per_head for uid in participant_ids}
    return _distribute_remainder(shares, total_inr, payer_id)


def unequal_split(total_inr: float, raw_amounts: dict, payer_id=None) -> dict:
    """raw_amounts: {user_id: amount}. Returned as given (rounded), NOT
    force-normalized to the total -- a mismatch here is surfaced as an
    anomaly by the caller rather than silently corrected, because an
    explicit per-person amount is a deliberate human decision."""
    return {uid: round(v, 2) for uid, v in raw_amounts.items()}


def percentage_split(total_inr: float, raw_percentages: dict, payer_id=None, normalize=True) -> dict:
    """raw_percentages: {user_id: pct}. If percentages don't sum to 100 and
    normalize=True, scales them proportionally so they do (documented
    policy - see DECISIONS.md 'percentage totals that don't add up')."""
    total_pct = sum(raw_percentages.values())
    if total_pct == 0:
        return {uid: 0.0 for uid in raw_percentages}
    if normalize and abs(total_pct - 100.0) > 0.01:
        factor = 100.0 / total_pct
        effective = {uid: pct * factor for uid, pct in raw_percentages.items()}
    else:
        effective = raw_percentages
    shares = {uid: total_inr * pct / 100.0 for uid, pct in effective.items()}
    return _distribute_remainder(shares, total_inr, payer_id)


def share_split(total_inr: float, raw_shares: dict, payer_id=None) -> dict:
    """raw_shares: {user_id: share_count} e.g. {Aisha: 2, Rohan: 1, Priya: 1}
    for a 2:1:1 weighting."""
    total_shares = sum(raw_shares.values())
    if total_shares == 0:
        return {uid: 0.0 for uid in raw_shares}
    shares = {uid: total_inr * s / total_shares for uid, s in raw_shares.items()}
    return _distribute_remainder(shares, total_inr, payer_id)
