# DECISIONS.md — decision log

## 1. Settlement vs. expense: two separate tables, not a flag on Expense
**Options considered:** (a) one `expenses` table with an `is_settlement`
boolean; (b) fully separate `settlements` table.
**Chose (b).** A settlement has different semantics (one payer, one
recipient, no "split" concept at all) and different failure modes (the
whole point of anomaly #3 is that a settlement got *miscategorized* as an
expense in the first place). Keeping them in one table with a flag would
make it easy to reintroduce that exact bug later (e.g. a query that
forgets to filter the flag). A separate table makes "this is not a shared
cost" structurally true rather than a runtime check.

## 2. Time-boxed group membership instead of static membership
**Options considered:** (a) a simple `group_members` many-to-many table;
(b) `joined_at`/`left_at` per membership row, allowing re-joining.
**Chose (b).** This is the direct answer to Sam's complaint. A static
membership list can only describe "who's in the group right now," which is
precisely the bug that would charge Sam for March electricity. Time-boxing
membership means every expense's split is validated against who was
*actually* around on that date — including Dev, who joins and leaves twice
(a weekend visit, then the Goa trip) and needs to re-appear without a
special case.

## 3. Ledger (raw, traceable) is the source of truth; simplified settle-up is a suggestion
**Options considered:** (a) only show simplified "who pays whom" numbers
(what Aisha asked for); (b) only show the raw per-expense ledger (what
Rohan asked for); (c) both, with the raw ledger as ground truth.
**Chose (c).** Aisha and Rohan's requests aren't actually in conflict —
Aisha wants a *summary view*, Rohan wants the ability to *drill into* the
same underlying numbers. Computing simplified debts directly from raw
balances (rather than trying to track "simplified transactions" as their
own persisted thing) means the two views can never drift apart, and the
suggestion is clearly presented as a suggestion, not history — it invents
payment pairings (e.g. "Priya pays Dev") that never actually happened as a
real transaction.

## 4. FX rate: a fixed, documented constant (1 USD = ₹83.50)
**Options considered:** (a) call a live FX API pinned to the transaction
date; (b) a fixed documented rate; (c) refuse to convert and just flag it.
**Chose (b).** A live historical-rate API is the "correct" production
answer but is out of scope for a 2-day intern assignment with no internet
access baked into the grading environment, and (c) fails Priya's actual
request (she wants the dollar treated as a dollar, not left unconverted).
A fixed, clearly-documented rate is honest about its own limitation while
still solving the real problem, and the original USD amount is always kept
alongside the converted figure so the conversion is auditable and easy to
swap for a real rate later.

## 5. Rounding remainder goes to the payer
**Options considered:** (a) truncate and lose a paisa or two; (b) assign
the rounding remainder to the payer; (c) assign it to a random/first
participant.
**Chose (b).** Splitting ₹900 three ways is ₹300.00 each — clean. Splitting
₹899.995 or an odd percentage split isn't always this clean, and *someone*
has to absorb a paisa. Giving it to the payer (falling back to the first
participant if the payer isn't one of the split participants) is
deterministic, matches what most consumer split-expense apps do, and means
"who eats the rounding" is never a surprise decided differently row to row.

## 6. Percentage totals that don't add up: normalize proportionally, don't reject
**Options considered:** (a) reject the row outright; (b) treat the
percentages literally, leaving 10% of the expense unaccounted for; (c)
scale all percentages proportionally so they sum to 100% while preserving
their relative weights.
**Chose (c).** Rejecting a real historical expense just because someone's
mental arithmetic was off (30+30+30+20=110) throws away real data
unnecessarily. Leaving 10% of an expense un-owed by anyone is worse — it
silently makes the numbers not add up, which is exactly what Rohan doesn't
want. Proportional scaling preserves everyone's *relative* share (the
30/30/30/20 pattern) while guaranteeing the split still equals the full
expense, and the before/after percentages are logged so nothing is hidden.

## 7. Guests (non-flatmates in a split) are tracked but not chased for balances
**Options considered:** (a) refuse to import a row with an unrecognized
participant; (b) silently drop the guest from the split, shrinking
everyone else's share; (c) create a lightweight guest user, include them in
the split for an accurate breakdown, but exclude them from the
"who-owes-the-group" settle-up view.
**Chose (c).** (a) breaks the import for a legitimate one-off case; (b)
silently changes what everyone else owes, which is worse than the original
problem. A guest genuinely did cost money and that should show up in the
expense breakdown (accurate per-person cost, useful if Dev wants to know
what he's owed by Kabir), but a person who can't log in and has no ongoing
relationship with the group shouldn't appear in "settle up with the
flatmates" — Dev is expected to collect from Kabir directly, outside the
app.

## 8. Nothing destructive happens without approval — held-back rows, not silent fixes
**Options considered:** (a) auto-resolve everything with a documented
policy (simplest); (b) hold *every* anomaly for approval (safest, but
defeats the purpose of automation); (c) split anomalies into
"mechanical/reversible" (auto-resolved) vs. "judgment call / could
misattribute money" (held for approval).
**Chose (c).** Meera's request is specific: she wants to approve
*deletions and changes*, not rubber-stamp every whitespace fix. Normalizing
"priya" to "Priya" is not a judgment call; deciding whether "Rohan paid
Aisha back" should silently become a different kind of financial record
is. Six rows in this dataset genuinely need a human: two duplicate
candidates, two mislabeled settlements, one missing payer, one impossible
date — everything else is auto-resolved with its policy logged for
visibility.

## 9. `resolution.py` is a simplified second pass, not the full pipeline replayed
The approval workflow handles the four concrete shapes of held-back row
that actually occur in this dataset (settlement reclassification,
duplicate confirm/reject, and rebuilding a single expense from an override)
rather than recursively re-invoking the entire `importer.py` pipeline for
an arbitrary future anomaly type. A production version serving many
different CSVs over time would probably refactor the per-row logic in
`importer.py` into a single reusable function called by both the first pass
and the resolution pass. For this dataset and this assignment, duplicating
the (small) amount of logic needed keeps `resolution.py` readable and
easy to explain line-by-line, which matters more here than DRY-ness given
the live-session requirement to walk through exactly what happens to any
given row.

## 10. Auth: PBKDF2 + opaque bearer tokens, not JWT/OAuth
**Options considered:** (a) full OAuth2/JWT stack; (b) simple
salted-hash + DB-backed session token.
**Chose (b).** This is a login *module* for four to six flatmates, not a
multi-tenant SaaS product. JWTs add revocation complexity (you can't cheaply
invalidate a JWT before it expires) for no benefit at this scale, and a
DB-backed session token can be revoked by deleting a row. stdlib
`hashlib.pbkdf2_hmac` avoids pulling in a native-dependency crypto wheel
for a 2-day project.

## 11. Single SQLite file, not Postgres
**Options considered:** SQLite vs. Postgres/MySQL.
**Chose SQLite.** The assignment requires "a relational DB," not a specific
engine, and this app has one write-heavy actor (the CSV import) and a
handful of reader flatmates — SQLite is genuinely sufficient and removes an
entire deployment dependency (a managed DB instance) for something that
needs to ship in two days. `database.py` isolates the connection string
behind one constant, so swapping to Postgres later is a one-line change
plus a migration tool, not a rewrite.

## 12. Frontend: a single static HTML/JS page, no framework/build step
**Options considered:** React/Vite SPA vs. plain HTML+JS served by FastAPI.
**Chose plain HTML+JS.** The functional surface area (login, a handful of
tables, one multi-row form, a modal) doesn't need component state
management, and skipping a JS build step means the whole app is "clone,
`pip install`, run one script" with zero Node toolchain to go wrong during
a live evaluation session.

## 13. Member-add is search-driven (typeahead), not free-text username entry
**Options considered:** (a) keep a plain text field where the user types an
exact username; (b) a search-as-you-type dropdown showing display name +
username for every match.
**Chose (b).** A plain username field has two real failure modes: the adder
doesn't actually know anyone's exact username, and if two different people
share a first name (two "Priya"s with different usernames), a typed name
is genuinely ambiguous — you can silently add the wrong person's account
to the group. The dropdown always shows `Display Name (@username)` side by
side, so picking is unambiguous by construction rather than by asking
people to remember exact usernames. `GET /users/search` also excludes
people already active in the target group, so the list only ever shows
someone who could actually be added.

## 14. A user can't be added to a group twice while already active
This was a latent bug, not a design choice: nothing previously stopped
`POST /groups/{id}/members` from creating a second active
`GroupMembership` row for someone already in the group. Since
`is_active_member()` only checks "does *any* window cover this date," a
duplicate row didn't break the true/false membership check — but
`GET /groups/{id}/members` returns every row unfiltered, and the frontend
builds its default expense-split participant list directly from that
response. Two active rows for the same person meant they'd appear twice
in a fresh equal split and be charged double. Fixed by rejecting a second
active-membership row for the same person with a clear 400, surfaced in
the UI as a toast rather than a silent failure.
