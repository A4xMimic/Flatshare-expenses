"""
Deliberately simple auth: salted PBKDF2 password hashing (stdlib only, no
extra native-dependency wheels to fight with) + an opaque bearer token
stored in a DB table. This is a login MODULE for a 2-day intern assignment,
not a production auth system -- see DECISIONS.md for why we didn't reach
for a full OAuth/JWT stack here.
"""
import hashlib
import os
import secrets
from datetime import datetime, timedelta

from sqlalchemy import Column, Integer, String, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from .models import Base, User

PBKDF2_ITERATIONS = 260_000


class Session(Base):
    __tablename__ = "sessions"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    token = Column(String, unique=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)

    user = relationship("User")


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, digest_hex = stored_hash.split("$")
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ITERATIONS)
    return secrets.compare_digest(digest.hex(), digest_hex)


def create_session(db, user: User, ttl_hours: int = 24 * 14) -> str:
    token = secrets.token_urlsafe(32)
    s = Session(user_id=user.id, token=token, expires_at=datetime.utcnow() + timedelta(hours=ttl_hours))
    db.add(s)
    db.commit()
    return token


def get_user_from_token(db, token: str):
    if not token:
        return None
    s = db.query(Session).filter(Session.token == token).first()
    if not s or s.expires_at < datetime.utcnow():
        return None
    return s.user
