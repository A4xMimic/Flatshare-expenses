from datetime import datetime
from typing import Optional, List

from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .database import engine, get_db
from .models import (
    Base, User, Group, GroupMembership, Expense, ExpenseSplit, Settlement,
    ImportBatch, ImportAnomaly,
)
from . import auth as auth_module
from . import importer as importer_module
from . import resolution as resolution_module
from . import balances as balances_module
from . import split_engine

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Flatshare Expenses API")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


@app.exception_handler(ValueError)
async def value_error_handler(request, exc: ValueError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ---------- auth dependency ----------
def get_current_user(authorization: Optional[str] = Header(None), db: Session = Depends(get_db)) -> User:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1]
    user = auth_module.get_user_from_token(db, token)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user


# ---------- schemas ----------
class SignupRequest(BaseModel):
    username: str
    password: str
    display_name: str


class LoginRequest(BaseModel):
    username: str
    password: str


class GroupCreateRequest(BaseModel):
    name: str


class MemberAddRequest(BaseModel):
    username: Optional[str] = None
    user_id: Optional[int] = None
    joined_at: Optional[str] = None


class ExpenseCreateRequest(BaseModel):
    group_id: int
    description: str
    expense_date: str
    paid_by_username: str
    amount: float
    currency: str = "INR"
    split_type: str  # equal | unequal | percentage | share
    participants: dict  # {username: raw_value}  (raw_value ignored for 'equal')
    notes: Optional[str] = ""


class SettlementCreateRequest(BaseModel):
    group_id: int
    paid_by_username: str
    paid_to_username: str
    amount: float
    settled_at: Optional[str] = None
    notes: Optional[str] = ""


class ApproveRequest(BaseModel):
    group_id: int
    overrides: Optional[dict] = None


# ---------- auth routes ----------
@app.post("/auth/signup")
def signup(req: SignupRequest, db: Session = Depends(get_db)):
    username = req.username.strip().lower()
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(400, "Username already exists")
    user = User(username=username, display_name=req.display_name,
                password_hash=auth_module.hash_password(req.password))
    db.add(user)
    db.commit()
    token = auth_module.create_session(db, user)
    return {"token": token, "user": {"id": user.id, "username": user.username, "display_name": user.display_name}}


@app.post("/auth/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    username = req.username.strip().lower()
    user = db.query(User).filter(User.username == username).first()
    if not user or not user.password_hash or not auth_module.verify_password(req.password, user.password_hash):
        raise HTTPException(401, "Invalid username or password")
    token = auth_module.create_session(db, user)
    return {"token": token, "user": {"id": user.id, "username": user.username, "display_name": user.display_name}}


@app.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "username": user.username, "display_name": user.display_name}


# ---------- group routes ----------
@app.post("/groups")
def create_group(req: GroupCreateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    group = Group(name=req.name, created_by=user.id)
    db.add(group)
    db.flush()
    db.add(GroupMembership(group_id=group.id, user_id=user.id, joined_at=datetime.utcnow()))
    db.commit()
    return {"id": group.id, "name": group.name}


@app.get("/groups")
def list_my_groups(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(GroupMembership).filter(GroupMembership.user_id == user.id).all()
    seen = {}
    for r in rows:
        seen[r.group_id] = db.query(Group).get(r.group_id)
    return [{"id": g.id, "name": g.name} for g in seen.values()]


@app.get("/groups/{group_id}/members")
def list_members(group_id: int, db: Session = Depends(get_db)):
    rows = db.query(GroupMembership).filter(GroupMembership.group_id == group_id).all()
    out = []
    for r in rows:
        u = db.query(User).get(r.user_id)
        out.append({
            "user_id": u.id, "username": u.username, "display_name": u.display_name, "is_guest": u.is_guest,
            "joined_at": r.joined_at.isoformat(), "left_at": r.left_at.isoformat() if r.left_at else None,
            "active": r.left_at is None,
        })
    return out


@app.get("/users/search")
def search_users(q: str = "", group_id: Optional[int] = None, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Powers the member-add autocomplete. Always returns username alongside
    display_name so two different people who happen to share a first name
    (e.g. two "Priya"s with different usernames) are never ambiguous to
    pick between. Excludes people already active in the given group."""
    query = db.query(User).filter(User.is_guest.is_(False))
    q = q.strip().lower()
    if q:
        like = f"%{q}%"
        query = query.filter(
            (User.username.ilike(like)) | (User.display_name.ilike(like))
        )
    results = query.order_by(User.display_name).limit(10).all()
    if group_id is not None:
        active_ids = {
            m.user_id for m in db.query(GroupMembership).filter(
                GroupMembership.group_id == group_id, GroupMembership.left_at.is_(None)
            ).all()
        }
        results = [u for u in results if u.id not in active_ids]
    return [{"id": u.id, "username": u.username, "display_name": u.display_name} for u in results]


@app.post("/groups/{group_id}/members")
def add_member(group_id: int, req: MemberAddRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if req.user_id is not None:
        u = db.query(User).get(req.user_id)
    elif req.username:
        u = db.query(User).filter(User.username == req.username.strip().lower()).first()
    else:
        raise HTTPException(400, "Provide either user_id or username")
    if not u:
        raise HTTPException(404, "No such user")

    already_active = db.query(GroupMembership).filter(
        GroupMembership.group_id == group_id, GroupMembership.user_id == u.id,
        GroupMembership.left_at.is_(None),
    ).first()
    if already_active:
        raise HTTPException(400, f"{u.display_name} is already an active member of this group")

    joined = datetime.fromisoformat(req.joined_at) if req.joined_at else datetime.utcnow()
    db.add(GroupMembership(group_id=group_id, user_id=u.id, joined_at=joined))
    db.commit()
    return {"ok": True, "user_id": u.id, "display_name": u.display_name}


@app.post("/groups/{group_id}/members/{user_id}/remove")
def remove_member(group_id: int, user_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = (db.query(GroupMembership)
         .filter(GroupMembership.group_id == group_id, GroupMembership.user_id == user_id,
                 GroupMembership.left_at.is_(None))
         .first())
    if not m:
        raise HTTPException(404, "Active membership not found")
    m.left_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


# ---------- expense routes ----------
@app.post("/expenses")
def create_expense(req: ExpenseCreateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payer = db.query(User).filter(User.username == req.paid_by_username.strip().lower()).first()
    if not payer:
        raise HTTPException(404, "Payer not found")
    fx_rate = importer_module.FX_RATE_USD_TO_INR if req.currency.upper() == "USD" else 1.0
    amount_inr = round(req.amount * fx_rate, 2)

    user_map = {}
    for uname in req.participants.keys():
        u = db.query(User).filter(User.username == uname.strip().lower()).first()
        if not u:
            raise HTTPException(404, f"Participant '{uname}' not found")
        user_map[uname] = u

    ids_and_raw = {user_map[uname].id: val for uname, val in req.participants.items()}
    participant_ids = list(ids_and_raw.keys())

    if req.split_type == "equal":
        shares = split_engine.equal_split(amount_inr, participant_ids, payer.id)
    elif req.split_type == "unequal":
        shares = split_engine.unequal_split(amount_inr, ids_and_raw, payer.id)
    elif req.split_type == "percentage":
        shares = split_engine.percentage_split(amount_inr, ids_and_raw, payer.id, normalize=True)
    elif req.split_type == "share":
        shares = split_engine.share_split(amount_inr, ids_and_raw, payer.id)
    else:
        raise HTTPException(400, "Unknown split_type")

    expense = Expense(
        group_id=req.group_id, description=req.description,
        expense_date=datetime.fromisoformat(req.expense_date), paid_by_id=payer.id,
        original_amount=req.amount, original_currency=req.currency.upper(), fx_rate_to_inr=fx_rate,
        amount_inr=amount_inr, split_type=req.split_type, notes=req.notes or "", status="active", source="manual",
    )
    db.add(expense)
    db.flush()
    for uid in participant_ids:
        db.add(ExpenseSplit(expense_id=expense.id, user_id=uid, raw_input_value=ids_and_raw.get(uid),
                             share_amount_inr=shares.get(uid, 0.0)))
    db.commit()
    return {"id": expense.id}


@app.get("/groups/{group_id}/expenses")
def list_expenses(group_id: int, db: Session = Depends(get_db)):
    exps = db.query(Expense).filter(Expense.group_id == group_id).order_by(Expense.expense_date).all()
    out = []
    for e in exps:
        payer = db.query(User).get(e.paid_by_id) if e.paid_by_id else None
        out.append({
            "id": e.id, "description": e.description, "date": e.expense_date.isoformat(),
            "paid_by": payer.display_name if payer else None, "amount_inr": e.amount_inr,
            "original_amount": e.original_amount, "original_currency": e.original_currency,
            "split_type": e.split_type, "status": e.status, "source": e.source,
            "splits": [{"user": db.query(User).get(s.user_id).display_name, "amount": s.share_amount_inr}
                       for s in e.splits],
        })
    return out


# ---------- settlements ----------
@app.post("/settlements")
def create_settlement(req: SettlementCreateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    payer = db.query(User).filter(User.username == req.paid_by_username.strip().lower()).first()
    payee = db.query(User).filter(User.username == req.paid_to_username.strip().lower()).first()
    if not payer or not payee:
        raise HTTPException(404, "User not found")
    s = Settlement(
        group_id=req.group_id, paid_by_id=payer.id, paid_to_id=payee.id, amount_inr=round(req.amount, 2),
        settled_at=datetime.fromisoformat(req.settled_at) if req.settled_at else datetime.utcnow(),
        notes=req.notes or "", source="manual",
    )
    db.add(s)
    db.commit()
    return {"id": s.id}


# ---------- balances ----------
@app.get("/groups/{group_id}/balances")
def group_balances(group_id: int, db: Session = Depends(get_db)):
    net = balances_module.get_group_net_balances(db, group_id)
    out = {}
    for uid, bal in net.items():
        u = db.query(User).get(uid)
        out[u.display_name] = bal
    suggestions = balances_module.simplify_debts(net)
    suggestion_named = []
    for s in suggestions:
        from_u = db.query(User).get(s["from_user_id"])
        to_u = db.query(User).get(s["to_user_id"])
        suggestion_named.append({"from": from_u.display_name, "to": to_u.display_name, "amount": s["amount"]})
    return {"net_balances": out, "settle_up_suggestions": suggestion_named}


@app.get("/groups/{group_id}/users/{user_id}/ledger")
def user_ledger(group_id: int, user_id: int, db: Session = Depends(get_db)):
    return balances_module.get_user_ledger(db, group_id, user_id)


# ---------- CSV import ----------
@app.post("/groups/{group_id}/import")
def import_expenses(group_id: int, filepath: str, imported_by_user_id: int,
                     user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    result = importer_module.import_csv(db, group_id, filepath, imported_by_user_id)
    return result


@app.get("/groups/{group_id}/import/latest")
def latest_import_batch(group_id: int, db: Session = Depends(get_db)):
    batch = (db.query(ImportBatch).filter(ImportBatch.group_id == group_id)
             .order_by(ImportBatch.id.desc()).first())
    if not batch:
        raise HTTPException(404, "No import has been run for this group yet")
    return import_report(group_id, batch.id, db)


@app.get("/groups/{group_id}/import/report/{batch_id}")
def import_report(group_id: int, batch_id: int, db: Session = Depends(get_db)):
    batch = db.query(ImportBatch).get(batch_id)
    if not batch or batch.group_id != group_id:
        raise HTTPException(404, "Import batch not found")
    anomalies = db.query(ImportAnomaly).filter(ImportAnomaly.batch_id == batch_id).order_by(
        ImportAnomaly.row_number).all()
    return {
        "batch": {"id": batch.id, "filename": batch.filename, "total_rows": batch.total_rows,
                  "anomaly_count": batch.anomaly_count, "imported_at": batch.imported_at.isoformat()},
        "anomalies": [{
            "id": a.id, "row_number": a.row_number, "types": a.anomaly_types, "description": a.description,
            "policy_applied": a.policy_applied, "status": a.resolution_status,
            "linked_expense_id": a.linked_expense_id,
        } for a in anomalies],
    }


@app.get("/groups/{group_id}/import/pending")
def pending_anomalies(group_id: int, db: Session = Depends(get_db)):
    batch_ids = [b.id for b in db.query(ImportBatch).filter(ImportBatch.group_id == group_id).all()]
    rows = db.query(ImportAnomaly).filter(
        ImportAnomaly.batch_id.in_(batch_ids), ImportAnomaly.resolution_status == "pending_approval"
    ).all()
    return [{
        "id": a.id, "row_number": a.row_number, "types": a.anomaly_types, "description": a.description,
        "policy_applied": a.policy_applied, "raw_row": a.raw_row_json,
    } for a in rows]


@app.post("/import/anomalies/{anomaly_id}/approve")
def approve_anomaly_route(anomaly_id: int, req: ApproveRequest, user: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
    a = resolution_module.approve_anomaly(db, anomaly_id, req.group_id, user.id, req.overrides)
    return {"id": a.id, "status": a.resolution_status, "linked_expense_id": a.linked_expense_id}


@app.post("/import/anomalies/{anomaly_id}/reject")
def reject_anomaly_route(anomaly_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = resolution_module.reject_anomaly(db, anomaly_id, user.id)
    return {"id": a.id, "status": a.resolution_status, "linked_expense_id": a.linked_expense_id}


@app.post("/setup/seed-demo")
def seed_demo(db: Session = Depends(get_db)):
    """Convenience endpoint used only by the demo/import script -- creates
    the real Aisha/Rohan/Priya/Meera/Dev/Sam group + membership timeline."""
    group = importer_module.seed_default_group(db)
    return {"group_id": group.id, "name": group.name}


import os as _os
_FRONTEND_DIR = _os.path.join(_os.path.dirname(__file__), "..", "..", "frontend")
app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
