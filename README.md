# Flatshare — shared expenses app

Built for the Spreetail "Build a Shared Expenses App" assignment.

## What this is

A small full-stack app for a group of flatmates to track shared expenses,
manage who's currently in the group, split bills every which way, settle up,
and import their messy historical spreadsheet without losing or silently
mangling any of it.

- **Backend:** Python, FastAPI, SQLAlchemy, SQLite (relational, as required)
- **Frontend:** a single static HTML/JS page (no build step) served by the
  same FastAPI app
- **AI tool used:** Claude (Anthropic), used as the primary development
  collaborator for design, code, and docs. See `AI_USAGE.md` for prompts
  used and concrete mistakes it made that I had to catch and fix.

## Project layout

```
backend/
  app/
    models.py        - SQLAlchemy schema
    database.py       - engine/session setup
    auth.py            - password hashing + session tokens
    split_engine.py    - equal/unequal/percentage/share split math
    balances.py        - net balances, per-user traceable ledger, settle-up suggestion
    importer.py         - CSV import: anomaly detection + policy application
    resolution.py       - approve/reject workflow for held-back anomalies
    main.py               - FastAPI routes
  scripts/
    seed_and_import.py    - one-shot: create DB, seed group, import CSV
  requirements.txt
frontend/
  index.html            - the whole UI (vanilla JS, no framework)
data/
  expenses_export.csv    - the original file, byte-for-byte, never hand-edited
SCOPE.md                  - anomaly log + schema notes
DECISIONS.md               - decision log
AI_USAGE.md                  - AI usage log
```

## Running the tests

```bash
cd backend
python3 -m pytest tests/ -v
```

35 automated tests against a real (temp, isolated) SQLite DB — not mocks —
covering: auth edge cases (wrong password, duplicate signup, missing/bad
token), group + time-boxed membership lifecycle (add/remove/rejoin), all
four split types with exact-sum assertions, USD conversion, zero-sum
balance + ledger-traceability checks, and the full CSV import → anomaly →
approve/reject workflow including the double-approval error path. All 35
currently pass.

## Running it locally

Requires Python 3.10+.

```bash
cd backend
pip install -r requirements.txt
python3 scripts/seed_and_import.py     # creates flatshare.db, seeds the group, imports the CSV
python3 -m uvicorn app.main:app --reload --port 8000
```

Open `http://localhost:8000`. Log in with any of the seeded demo accounts:

| username | password |
|---|---|
| aisha, rohan, priya, meera, dev, sam | `flat123` |

The seed script prints the full import anomaly report to the console. You
can also see it in the app under **Import & anomalies**, including the six
items that were deliberately held back and are waiting for a human decision
(Meera's requirement — nothing gets auto-deleted or auto-changed).

To re-run the import from scratch: delete `backend/flatshare.db` and re-run
the seed script.

## Deploying it

This sandbbox can't reach a public hosting provider or push to a real GitHub
account (network access here is restricted to package registries), so I
can't hand you a live URL directly from this environment. From your machine
it's a normal FastAPI + SQLite app, so any of these get you a public URL in
a few minutes:

1. **Render / Railway / Fly.io** — point them at this repo, build command
   `pip install -r backend/requirements.txt`, start command
   `python3 backend/scripts/seed_and_import.py && uvicorn app.main:app --host 0.0.0.0 --port $PORT --app-dir backend`.
2. A plain VM/VPS: same two commands behind `systemd` + nginx.

To publish the repo itself:
```bash
git remote add origin <your-empty-github-repo-url>
git push -u origin main
```
The local commit history (5+ commits, one per feature slice) will carry over
as-is — nothing needs to be squashed or rewritten.

## Answering the five flatmates directly

- **Aisha** ("one number per person"): the **Balances** tab shows net
  balance per person plus a settle-up suggestion (minimum transactions).
- **Rohan** ("no magic numbers"): click any name in the balances table to
  open their full ledger — every line item points at a real expense or
  settlement, and they sum exactly to the displayed balance.
- **Priya** ("half the trip was in dollars"): the importer detects
  non-INR currency, converts at a documented fixed rate, and always keeps
  the original amount/currency alongside the converted one (see
  `DECISIONS.md`).
- **Sam** ("why would March electricity affect my balance"): group
  membership is time-boxed (join/leave dates). The split engine checks
  actual membership as of the expense date, not just who's listed in the
  spreadsheet row or who's in the group today.
- **Meera** ("I want to approve anything the app deletes or changes"): six
  anomalies in the source data are destructive/judgment calls (duplicates,
  a mislabeled settlement, a missing payer, an impossible date) — none of
  them touch the ledger until approved via the **Import & anomalies** tab.
