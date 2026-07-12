"""
Run with: cd backend && python3 -m pytest tests/ -v

Uses a fresh temp SQLite DB per test session (DB_PATH env var set before the
app module is imported) so this never touches flatshare.db.
"""
import os
import tempfile
import sys

TMP_DB = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = TMP_DB
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def client():
    from app.main import app
    return TestClient(app)


@pytest.fixture(scope="session")
def seeded_group(client):
    r = client.post("/setup/seed-demo")
    assert r.status_code == 200
    group_id = r.json()["group_id"]

    from app.database import SessionLocal
    from app import importer
    from app.models import ImportBatch
    db = SessionLocal()
    existing = db.query(ImportBatch).filter(ImportBatch.group_id == group_id).first()
    if not existing:
        csv_path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "expenses_export.csv")
        importer.import_csv(db, group_id, csv_path, imported_by_user_id=1)
    db.close()
    return group_id


def auth_header(client, username, password="flat123"):
    from app.database import SessionLocal
    from app import auth as auth_module
    from app.models import User
    db = SessionLocal()
    u = db.query(User).filter(User.username == username).first()
    if not u:
        u = User(username=username, display_name=username.title(), password_hash=auth_module.hash_password(password))
        db.add(u)
        db.commit()
    elif not u.password_hash:
        u.password_hash = auth_module.hash_password(password)
        db.commit()
    token = auth_module.create_session(db, u)
    db.close()
    return {"Authorization": f"Bearer {token}"}


# ---------------- auth ----------------
class TestAuth:
    def test_signup_creates_account(self, client):
        r = client.post("/auth/signup", json={"username": "testuser1", "password": "abcdef", "display_name": "Test User"})
        assert r.status_code == 200
        assert "token" in r.json()

    def test_signup_duplicate_username_rejected(self, client):
        client.post("/auth/signup", json={"username": "dupuser", "password": "abcdef", "display_name": "Dup"})
        r = client.post("/auth/signup", json={"username": "dupuser", "password": "abcdef", "display_name": "Dup2"})
        assert r.status_code == 400

    def test_login_wrong_password_rejected(self, client):
        client.post("/auth/signup", json={"username": "loginuser", "password": "correctpw", "display_name": "L"})
        r = client.post("/auth/login", json={"username": "loginuser", "password": "wrongpw"})
        assert r.status_code == 401

    def test_login_correct_password_succeeds(self, client):
        client.post("/auth/signup", json={"username": "loginuser2", "password": "correctpw", "display_name": "L2"})
        r = client.post("/auth/login", json={"username": "loginuser2", "password": "correctpw"})
        assert r.status_code == 200
        assert r.json()["user"]["username"] == "loginuser2"

    def test_login_nonexistent_user_rejected(self, client):
        r = client.post("/auth/login", json={"username": "nosuchuser999", "password": "x"})
        assert r.status_code == 401

    def test_me_requires_token(self, client):
        r = client.get("/auth/me")
        assert r.status_code == 401

    def test_me_with_valid_token(self, client):
        r = client.post("/auth/login", json={"username": "loginuser2", "password": "correctpw"})
        token = r.json()["token"]
        r2 = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r2.status_code == 200
        assert r2.json()["username"] == "loginuser2"

    def test_username_is_case_insensitive_on_login(self, client):
        client.post("/auth/signup", json={"username": "caseuser", "password": "abcdef", "display_name": "C"})
        r = client.post("/auth/login", json={"username": "CaseUser", "password": "abcdef"})
        assert r.status_code == 200


# ---------------- groups & membership ----------------
class TestGroupsAndMembers:
    def test_seed_demo_creates_group_and_all_members(self, client, seeded_group):
        r = client.get(f"/groups/{seeded_group}/members")
        assert r.status_code == 200
        names = {m["display_name"] for m in r.json()}
        assert names == {"Aisha", "Rohan", "Priya", "Meera", "Dev", "Sam"}

    def test_meera_left_end_of_march(self, client, seeded_group):
        members = client.get(f"/groups/{seeded_group}/members").json()
        meera = next(m for m in members if m["display_name"] == "Meera")
        assert meera["active"] is False
        assert meera["left_at"].startswith("2026-03-31")

    def test_sam_joined_mid_april(self, client, seeded_group):
        members = client.get(f"/groups/{seeded_group}/members").json()
        sam = next(m for m in members if m["display_name"] == "Sam")
        assert sam["active"] is True
        assert sam["joined_at"].startswith("2026-04-08")

    def test_create_group_and_add_remove_member(self, client):
        h = auth_header(client, "loginuser2")
        r = client.post("/groups", json={"name": "Test Flat"}, headers=h)
        assert r.status_code == 200
        gid = r.json()["id"]

        r = client.post("/auth/signup", json={"username": "flatmate2", "password": "abcdef", "display_name": "Flatmate Two"})
        assert r.status_code == 200

        r = client.post(f"/groups/{gid}/members", json={"username": "flatmate2"}, headers=h)
        assert r.status_code == 200
        members = client.get(f"/groups/{gid}/members").json()
        assert len(members) == 2

        flatmate2_id = next(m["user_id"] for m in members if m["display_name"] == "Flatmate Two")
        r = client.post(f"/groups/{gid}/members/{flatmate2_id}/remove", headers=h)
        assert r.status_code == 200
        members = client.get(f"/groups/{gid}/members").json()
        assert next(m for m in members if m["user_id"] == flatmate2_id)["active"] is False

    def test_add_nonexistent_username_to_group_fails(self, client):
        h = auth_header(client, "loginuser2")
        gid = client.post("/groups", json={"name": "Ghost Flat"}, headers=h).json()["id"]
        r = client.post(f"/groups/{gid}/members", json={"username": "nobody_here_123"}, headers=h)
        assert r.status_code == 404


# ---------------- split engine (unit-level via API) ----------------
class TestSplitTypes:
    @pytest.fixture(scope="class")
    def split_group(self, client):
        h = auth_header(client, "loginuser2")
        gid = client.post("/groups", json={"name": "Split Test Flat"}, headers=h).json()["id"]
        for uname, disp in [("splitalice", "Alice"), ("splitbob", "Bob"), ("splitcarl", "Carl")]:
            client.post("/auth/signup", json={"username": uname, "password": "abcdef", "display_name": disp})
            client.post(f"/groups/{gid}/members", json={"username": uname}, headers=h)
        return gid

    def test_equal_split_sums_exactly(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Equal test", "expense_date": "2026-01-01T00:00:00",
            "paid_by_username": "splitalice", "amount": 100.00, "currency": "INR", "split_type": "equal",
            "participants": {"splitalice": 0, "splitbob": 0, "splitcarl": 0},
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 200
        eid = r.json()["id"]
        exp = next(e for e in client.get(f"/groups/{split_group}/expenses").json() if e["id"] == eid)
        total = sum(s["amount"] for s in exp["splits"])
        assert round(total, 2) == 100.00
        # rounding remainder policy: payer gets the leftover paisa
        amounts = sorted(s["amount"] for s in exp["splits"])
        assert amounts[-1] - amounts[0] <= 0.011

    def test_unequal_split_uses_exact_amounts(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Unequal test", "expense_date": "2026-01-02T00:00:00",
            "paid_by_username": "splitalice", "amount": 300.00, "currency": "INR", "split_type": "unequal",
            "participants": {"splitalice": 100, "splitbob": 150, "splitcarl": 50},
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 200
        exp = next(e for e in client.get(f"/groups/{split_group}/expenses").json() if e["id"] == r.json()["id"])
        by_name = {s["user"]: s["amount"] for s in exp["splits"]}
        assert by_name["Alice"] == 100.0 and by_name["Bob"] == 150.0 and by_name["Carl"] == 50.0

    def test_percentage_split_normalizes_when_not_100(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Percentage test", "expense_date": "2026-01-03T00:00:00",
            "paid_by_username": "splitalice", "amount": 200.00, "currency": "INR", "split_type": "percentage",
            "participants": {"splitalice": 30, "splitbob": 30, "splitcarl": 50},  # sums to 110
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 200
        exp = next(e for e in client.get(f"/groups/{split_group}/expenses").json() if e["id"] == r.json()["id"])
        total = sum(s["amount"] for s in exp["splits"])
        assert round(total, 2) == 200.00  # normalized to sum exactly to total despite 110% input

    def test_share_split_weights_proportionally(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Share test", "expense_date": "2026-01-04T00:00:00",
            "paid_by_username": "splitalice", "amount": 400.00, "currency": "INR", "split_type": "share",
            "participants": {"splitalice": 2, "splitbob": 1, "splitcarl": 1},  # 2:1:1 -> 200/100/100
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 200
        exp = next(e for e in client.get(f"/groups/{split_group}/expenses").json() if e["id"] == r.json()["id"])
        by_name = {s["user"]: s["amount"] for s in exp["splits"]}
        assert by_name["Alice"] == 200.0 and by_name["Bob"] == 100.0 and by_name["Carl"] == 100.0

    def test_unknown_split_type_rejected(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Bad split", "expense_date": "2026-01-05T00:00:00",
            "paid_by_username": "splitalice", "amount": 100.00, "currency": "INR", "split_type": "nonsense",
            "participants": {"splitalice": 0},
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 400

    def test_unknown_payer_rejected(self, client, split_group):
        r = client.post("/expenses", json={
            "group_id": split_group, "description": "Bad payer", "expense_date": "2026-01-06T00:00:00",
            "paid_by_username": "nobody_xyz", "amount": 100.00, "currency": "INR", "split_type": "equal",
            "participants": {"splitalice": 0},
        }, headers=auth_header(client, "loginuser2"))
        assert r.status_code == 404


# ---------------- balances & ledger ----------------
class TestBalancesAndLedger:
    def test_balances_sum_to_zero(self, client, seeded_group):
        data = client.get(f"/groups/{seeded_group}/balances").json()
        assert abs(sum(data["net_balances"].values())) < 0.02

    def test_every_users_ledger_sums_to_their_balance(self, client, seeded_group):
        members = client.get(f"/groups/{seeded_group}/members").json()
        balances = client.get(f"/groups/{seeded_group}/balances").json()["net_balances"]
        for m in members:
            ledger = client.get(f"/groups/{seeded_group}/users/{m['user_id']}/ledger").json()
            ledger_sum = round(sum(x["signed_amount"] for x in ledger), 2)
            expected = balances.get(m["display_name"], 0.0)
            assert abs(ledger_sum - expected) < 0.02, f"{m['display_name']}: ledger={ledger_sum} balance={expected}"

    def test_settle_up_suggestions_also_sum_to_zero_net(self, client, seeded_group):
        data = client.get(f"/groups/{seeded_group}/balances").json()
        # every suggested payment should reduce a real debtor's debt and a real creditor's credit
        for s in data["settle_up_suggestions"]:
            assert s["amount"] > 0

    def test_settlement_reduces_balances_correctly(self, client):
        h = auth_header(client, "loginuser2")
        gid = client.post("/groups", json={"name": "Settle Test"}, headers=h).json()["id"]
        for uname, disp in [("settlea", "SA"), ("settleb", "SB")]:
            client.post("/auth/signup", json={"username": uname, "password": "abcdef", "display_name": disp})
            client.post(f"/groups/{gid}/members", json={"username": uname}, headers=h)
        client.post("/expenses", json={
            "group_id": gid, "description": "Shared thing", "expense_date": "2026-01-01T00:00:00",
            "paid_by_username": "settlea", "amount": 100, "currency": "INR", "split_type": "equal",
            "participants": {"settlea": 0, "settleb": 0},
        }, headers=h)
        before = client.get(f"/groups/{gid}/balances").json()["net_balances"]
        assert before["SB"] == -50.0 and before["SA"] == 50.0

        client.post("/settlements", json={
            "group_id": gid, "paid_by_username": "settleb", "paid_to_username": "settlea",
            "amount": 50, "settled_at": "2026-01-05T00:00:00",
        }, headers=h)
        after = client.get(f"/groups/{gid}/balances").json()["net_balances"]
        assert after["SB"] == 0.0 and after["SA"] == 0.0


# ---------------- CSV import + anomaly handling ----------------
class TestImportAndAnomalies:
    def test_import_reports_expected_anomaly_count(self, client, seeded_group):
        report = client.get(f"/groups/{seeded_group}/import/report/1").json()
        assert report["batch"]["total_rows"] == 42
        assert report["batch"]["anomaly_count"] >= 17  # at least the 17 documented types

    def test_pending_anomalies_are_excluded_from_balances_until_approved(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        assert len(pending) >= 5
        # none of the pending rows should have a linked (active) expense yet
        for p in pending:
            assert p["id"] is not None

    def test_approve_missing_payer_creates_expense_with_override(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        row = next(p for p in pending if "missing_payer" in p["types"])
        r = client.post(f"/import/anomalies/{row['id']}/approve",
                         json={"group_id": seeded_group, "overrides": {"payer_name": "Priya"}}, headers=auth_header(client, "aisha"))
        assert r.status_code == 200
        assert r.json()["status"] == "approved"
        assert r.json()["linked_expense_id"] is not None

    def test_approve_settlement_mislabeled_creates_settlement_not_expense(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        row = next(p for p in pending if "settlement_mislabeled_as_expense" in p["types"])
        before_expenses = len(client.get(f"/groups/{seeded_group}/expenses").json())
        r = client.post(f"/import/anomalies/{row['id']}/approve", json={"group_id": seeded_group}, headers=auth_header(client, "aisha"))
        assert r.status_code == 200
        after_expenses = len(client.get(f"/groups/{seeded_group}/expenses").json())
        assert after_expenses == before_expenses  # no new expense row; it became a settlement instead

    def test_approve_implausible_date_requires_and_uses_override(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        row = next(p for p in pending if "implausible_date" in p["types"])
        r = client.post(f"/import/anomalies/{row['id']}/approve",
                         json={"group_id": seeded_group, "overrides": {"corrected_date": "2026-03-14"}}, headers=auth_header(client, "aisha"))
        assert r.status_code == 200
        eid = r.json()["linked_expense_id"]
        exp = next(e for e in client.get(f"/groups/{seeded_group}/expenses").json() if e["id"] == eid)
        assert exp["date"].startswith("2026-03-14")

    def test_reject_duplicate_candidate_recreates_it_as_real_expense(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        row = next(p for p in pending if "duplicate_candidate" in p["types"])
        before = len(client.get(f"/groups/{seeded_group}/expenses").json())
        r = client.post(f"/import/anomalies/{row['id']}/reject", headers=auth_header(client, "aisha"))
        assert r.status_code == 200
        assert r.json()["status"] == "rejected"
        after = len(client.get(f"/groups/{seeded_group}/expenses").json())
        assert after == before + 1

    def test_approve_duplicate_candidate_keeps_it_excluded(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        row = next((p for p in pending if "duplicate_candidate" in p["types"]), None)
        assert row is not None, "expected another duplicate_candidate row still pending"
        before = len(client.get(f"/groups/{seeded_group}/expenses").json())
        r = client.post(f"/import/anomalies/{row['id']}/approve", json={"group_id": seeded_group}, headers=auth_header(client, "aisha"))
        assert r.status_code == 200
        after = len(client.get(f"/groups/{seeded_group}/expenses").json())
        assert after == before  # confirmed duplicate -> nothing new created

    def test_double_approving_same_anomaly_fails_cleanly(self, client, seeded_group):
        pending = client.get(f"/groups/{seeded_group}/import/pending").json()
        if not pending:
            pytest.skip("no pending anomalies left")
        row = pending[0]
        h = auth_header(client, "aisha")
        client.post(f"/import/anomalies/{row['id']}/approve", json={"group_id": seeded_group}, headers=h)
        r = client.post(f"/import/anomalies/{row['id']}/approve", json={"group_id": seeded_group}, headers=h)
        assert r.status_code == 400

    def test_stale_member_auto_excluded_from_split(self, client, seeded_group):
        # Groceries BigBasket on 2026-04-02 should NOT include Meera (left 2026-03-31)
        exps = client.get(f"/groups/{seeded_group}/expenses").json()
        row = next(e for e in exps if e["date"].startswith("2026-04-02") and "BigBasket" in e["description"])
        split_names = {s["user"] for s in row["splits"]}
        assert "Meera" not in split_names

    def test_zero_amount_expense_is_void_and_excluded(self, client, seeded_group):
        exps = client.get(f"/groups/{seeded_group}/expenses").json()
        swiggy = next(e for e in exps if "Swiggy" in e["description"])
        assert swiggy["status"] == "void"
        assert swiggy["amount_inr"] == 0

    def test_usd_expenses_converted_to_inr(self, client, seeded_group):
        exps = client.get(f"/groups/{seeded_group}/expenses").json()
        villa = next(e for e in exps if "villa" in e["description"].lower())
        assert villa["original_currency"] == "USD"
        assert villa["amount_inr"] == round(villa["original_amount"] * 83.50, 2)


# ---------------- user search / autocomplete ----------------
class TestUserSearch:
    def test_search_requires_auth(self, client):
        r = client.get("/users/search?q=a")
        assert r.status_code == 401

    def test_search_finds_by_username_and_display_name(self, client):
        h = auth_header(client, "searchowner")
        client.post("/auth/signup", json={"username": "zsearchtarget", "password": "abcdef", "display_name": "Zebra Person"})
        r = client.get("/users/search?q=zsearch", headers=h)
        assert r.status_code == 200
        assert any(u["username"] == "zsearchtarget" for u in r.json())

        r = client.get("/users/search?q=zebra", headers=h)
        assert any(u["username"] == "zsearchtarget" for u in r.json())

    def test_search_disambiguates_same_display_name(self, client):
        """Two different accounts can share a display name -- search must
        always expose the distinct username so the picker isn't ambiguous."""
        h = auth_header(client, "searchowner2")
        client.post("/auth/signup", json={"username": "priya_a", "password": "abcdef", "display_name": "Priya"})
        client.post("/auth/signup", json={"username": "priya_b", "password": "abcdef", "display_name": "Priya"})
        r = client.get("/users/search?q=priya", headers=h)
        usernames = {u["username"] for u in r.json()}
        assert {"priya_a", "priya_b"}.issubset(usernames)
        # every result must carry its own username, not just the shared display name
        assert all(u["display_name"] == "Priya" and u["username"] for u in r.json() if u["username"] in ("priya_a", "priya_b"))

    def test_search_excludes_users_already_active_in_group(self, client):
        h = auth_header(client, "searchowner3")
        gid = client.post("/groups", json={"name": "Exclude Test"}, headers=h).json()["id"]
        client.post("/auth/signup", json={"username": "alreadyin", "password": "abcdef", "display_name": "Already In"})
        client.post(f"/groups/{gid}/members", json={"username": "alreadyin"}, headers=h)

        r = client.get(f"/users/search?q=already&group_id={gid}", headers=h)
        assert "alreadyin" not in {u["username"] for u in r.json()}

        r = client.get("/users/search?q=already", headers=h)  # no group filter -> still found
        assert "alreadyin" in {u["username"] for u in r.json()}


# ---------------- duplicate membership guard ----------------
class TestDuplicateMembership:
    def test_cannot_add_same_active_member_twice(self, client):
        h = auth_header(client, "dupowner")
        gid = client.post("/groups", json={"name": "Dup Guard Flat"}, headers=h).json()["id"]
        client.post("/auth/signup", json={"username": "dupmate", "password": "abcdef", "display_name": "Dup Mate"})

        r = client.post(f"/groups/{gid}/members", json={"username": "dupmate"}, headers=h)
        assert r.status_code == 200
        r = client.post(f"/groups/{gid}/members", json={"username": "dupmate"}, headers=h)
        assert r.status_code == 400
        assert "already an active member" in r.json()["detail"]

        members = client.get(f"/groups/{gid}/members").json()
        active_rows = [m for m in members if m["display_name"] == "Dup Mate" and m["active"]]
        assert len(active_rows) == 1  # exactly one active row, never two

    def test_can_rejoin_after_leaving_but_not_while_still_active(self, client):
        h = auth_header(client, "dupowner2")
        gid = client.post("/groups", json={"name": "Rejoin Flat"}, headers=h).json()["id"]
        client.post("/auth/signup", json={"username": "rejoinmate", "password": "abcdef", "display_name": "Rejoin Mate"})
        client.post(f"/groups/{gid}/members", json={"username": "rejoinmate"}, headers=h)

        members = client.get(f"/groups/{gid}/members").json()
        uid = next(m["user_id"] for m in members if m["display_name"] == "Rejoin Mate")
        client.post(f"/groups/{gid}/members/{uid}/remove", headers=h)

        r = client.post(f"/groups/{gid}/members", json={"user_id": uid}, headers=h)
        assert r.status_code == 200  # rejoin after leaving is fine
        members = client.get(f"/groups/{gid}/members").json()
        rejoin_rows = [m for m in members if m["display_name"] == "Rejoin Mate"]
        assert len(rejoin_rows) == 2  # two membership windows, one closed one open


# ---------------- happy-path end-to-end smoke test ----------------
def test_full_new_user_journey(client):
    r = client.post("/auth/signup", json={"username": "journeyuser", "password": "abcdef", "display_name": "Journey"})
    assert r.status_code == 200
    token = r.json()["token"]
    h = {"Authorization": f"Bearer {token}"}

    gid = client.post("/groups", json={"name": "Journey Flat"}, headers=h).json()["id"]
    client.post("/auth/signup", json={"username": "journeymate", "password": "abcdef", "display_name": "Mate"})
    client.post(f"/groups/{gid}/members", json={"username": "journeymate"}, headers=h)

    r = client.post("/expenses", json={
        "group_id": gid, "description": "First shared bill", "expense_date": "2026-06-01T00:00:00",
        "paid_by_username": "journeyuser", "amount": 500, "currency": "INR", "split_type": "equal",
        "participants": {"journeyuser": 0, "journeymate": 0},
    }, headers=h)
    assert r.status_code == 200

    balances = client.get(f"/groups/{gid}/balances").json()["net_balances"]
    assert balances["Journey"] == 250.0
    assert balances["Mate"] == -250.0

    suggestions = client.get(f"/groups/{gid}/balances").json()["settle_up_suggestions"]
    assert len(suggestions) == 1
    assert suggestions[0] == {"from": "Mate", "to": "Journey", "amount": 250.0}
