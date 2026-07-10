# SCOPE.md — anomaly log and schema

`expenses_export.csv` has 42 data rows. The importer flags 20 rows (some
with more than one problem) across **17 distinct anomaly types**. Every one
of these was found by running the actual importer against the actual file —
this is not a hypothetical list.

Each type below states: what it looks like, how the importer detects it,
and what it does about it. "Auto-resolved" = a deterministic, documented,
reversible fix is applied immediately and the row is imported active.
"Pending approval" = nothing is created; the row sits in a review queue
until a human approves (with an override, if needed) or rejects it.

## 1. Exact duplicate entry — `duplicate_candidate` (row 5)
"Dinner at Marina Bites" and "dinner - marina bites", same date/payer/amount.
**Detected:** same date + payer + (amount or normalized description).
**Policy:** held for approval. Approving confirms it's a duplicate (stays
excluded); rejecting recreates it as a genuine second expense.

## 2. Same event, different amount, different logger — `duplicate_candidate` (row 24)
"Dinner at Thalassa" (Aisha, ₹2,400) and "Thalassa dinner" (Rohan, ₹2,450),
same date, same people, note says "Aisha also logged this I think hers is
wrong". **Detected:** same date, ≥50% description-word overlap, ≥2
overlapping participants — even with a different payer and amount.
**Policy:** held for approval (the first-seen row, Aisha's, is provisionally
kept active; Rohan's is the one flagged). A human decides which amount is
correct; this is exactly the kind of silent-guess the brief warns against.

## 3. Settlement logged as an expense — `settlement_mislabeled_as_expense` (rows 13, 37)
"Rohan paid Aisha back" has no split_type and one recipient who isn't the
payer. "Sam deposit share" has split_type=equal but only one recipient
(Aisha) who isn't the payer — a personal transfer disguised as a shared
cost. **Detected:** split_type blank, OR exactly one non-payer recipient.
**Policy:** held for approval; on approval, reclassified into the
`settlements` table (not `expenses`) — see DECISIONS.md.

## 4. Missing payer — `missing_payer` (row 12)
"House cleaning supplies" has no payer at all. **Detected:** payer field
empty. **Policy:** held for approval — guessing a payer would misattribute
real money, so the importer refuses to guess.

## 5. Implausible date (typo'd year) — `implausible_date` (row 26)
"Airport cab" dated 2014-03-01, a decade before the group existed.
**Detected:** year outside 2025–2027. **Policy:** held for approval; the
corrected date must be supplied by a human via an override.

## 6. Ambiguous date format — `date_outside_expected_range` (row 33)
"Deep cleaning service" dated 2026-05-04, a week after the group's last
recorded activity (source note: "is this April 5 or May 4? format is a
mess"). **Detected:** date outside the Feb–Apr 2026 window most rows fall
in, but still a plausible date (unlike #5). **Policy:** auto-resolved —
kept as parsed since we have no basis to silently "correct" it either way,
but flagged for human awareness. This is deliberately treated differently
from #5: an out-of-range-but-plausible date doesn't get blocked, an
impossible one does.

## 7. Inconsistent name casing/whitespace — `name_normalized` (rows 8, 10, 26 payer)
"priya", "Priya S", "rohan " (trailing space). **Detected:** case-insensitive
match against known first names, plus a first-token match for suffixed
variants. **Policy:** auto-resolved, normalized to the canonical display
name, logged for visibility.

## 8. Foreign currency treated as if it were rupees — `foreign_currency` (rows 19, 20, 22, 25)
The Goa trip: villa booking, beach lunch, parasailing, and its refund are
all in USD. **Detected:** currency column = USD. **Policy:** auto-resolved,
converted at a fixed documented rate (1 USD = ₹83.50 — see DECISIONS.md),
with the original USD amount preserved alongside the converted INR amount
so nothing is silently overwritten (Priya's requirement).

## 9. Negative amount — `negative_amount` (row 25)
"Parasailing refund", -$30. **Detected:** converted amount < 0.
**Policy:** auto-resolved — treated as a legitimate credit/refund, not an
error. It reduces the payer's credit and reduces each participant's share
by the same math used for a normal equal split, just with a negative total.
Explicitly logged rather than silently allowed through, because the brief
calls this exact question out.

## 10. Guest participant who isn't a flatmate — `guest_participant` (row 22)
"Dev's friend Kabir" appears in one Parasailing split. **Detected:** name
pattern `"X's friend Y"`. **Policy:** auto-resolved — Kabir is created as a
guest user (flag `is_guest`), included in that expense's split for an
accurate per-person cost breakdown, but excluded from the "who owes the
group" settle-up view. Dev is responsible for collecting from Kabir in
cash — see DECISIONS.md.

## 11. Ex-member still listed in a split — `stale_member_in_split` (row 35)
"Groceries BigBasket" on 2026-04-02 lists Meera, who moved out 2026-03-31.
**Detected:** cross-checking each split_with name against actual
`group_memberships` windows as of the expense date, not just trusting the
column. **Policy:** auto-resolved — Meera excluded, her share redistributed
among the still-active participants. This is the general mechanism that
also answers Sam's complaint (he's simply never in a split before his
join date, because the same check runs for every row).

## 12. Missing currency — `missing_currency` (row 27)
"Groceries DMart" (2026-03-15) has a blank currency column (note: "forgot
to set currency"). **Detected:** empty currency field. **Policy:**
auto-resolved — defaulted to INR, the group's home currency.

## 13. Zero-amount expense — `zero_amount` (row 30)
"Dinner order Swiggy", ₹0 (note: "counted twice earlier, fixing later").
**Detected:** amount = 0. **Policy:** auto-resolved — imported with
`status='void'` for audit-trail completeness, excluded from all balance
math.

## 14. Percentages that don't sum to 100 — `percentage_mismatch` (rows 14, 31)
"Pizza Friday" and "Weekend brunch" both have percentage splits totalling
110%. **Detected:** sum of given percentages ≠ 100 (±0.01). **Policy:**
auto-resolved — scaled proportionally so they sum to 100% while keeping
their relative weights, and the before/after totals are logged.

## 15. Sub-paisa precision — `sub_paisa_precision` (row 9)
"Cylinder refill" = ₹899.995. **Detected:** amount has more than 2 decimal
places. **Policy:** auto-resolved — rounded to the nearest paisa (standard
rounding).

## 16. split_type says one thing, split_details says another — `split_type_details_conflict` (row 41)
"Furniture for common room" has `split_type=equal` but also populated
`split_details` (implying an unequal/weighted split). **Detected:**
split_details present while split_type is 'equal'. **Policy:**
auto-resolved — split_type is treated as authoritative, split_details
ignored, and the conflict is logged so nobody wonders why the numbers don't
match the (ignored) column.

## 17. Unequal-split amounts that don't sum to the total (generic safeguard)
No row in this file actually hits this, but the importer checks for it on
every `unequal` row anyway (`unequal_mismatch`) and logs a discrepancy
rather than silently rescaling someone's explicitly-typed amount, since an
exact per-person figure is a deliberate human decision and shouldn't be
"corrected" the way a percentage typo is.

---

# Database schema (see `backend/app/models.py` for the SQLAlchemy source)

- **users** — id, username, display_name, password_hash (nullable — guests
  never log in), is_guest, created_at
- **groups** — id, name, created_by, created_at
- **group_memberships** — id, group_id, user_id, joined_at, **left_at
  (nullable = currently active)**. A user can have more than one row per
  group (Dev joins and leaves twice across two visits).
- **expenses** — id, group_id, description, expense_date, paid_by_id
  (nullable), original_amount, original_currency, fx_rate_to_inr,
  amount_inr, split_type, notes, **status** (active / pending_review /
  duplicate_rejected / void), source (manual/import), created_at
- **expense_splits** — id, expense_id, user_id, raw_input_value (the %,
  share count, or unequal amount as originally given), share_amount_inr
  (final computed amount) — one row per participant per expense, so any
  balance can always be traced back to its components
- **settlements** — id, group_id, paid_by_id, paid_to_id, amount_inr,
  settled_at, notes, source
- **import_batches** — id, group_id, filename, imported_at, imported_by,
  total_rows, anomaly_count
- **import_anomalies** — id, batch_id, row_number, raw_row_json,
  anomaly_types, description, policy_applied, resolution_status
  (auto_resolved / pending_approval / approved / rejected), resolved_by,
  resolved_at, linked_expense_id — this table IS the import report
  (Deliverable #6); the app's "Import & anomalies" tab is just a view over it
- **sessions** (in `auth.py`) — id, user_id, token, created_at, expires_at
