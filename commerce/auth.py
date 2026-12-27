from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from commerce.models import AuthToken, User, ensure_utc, utcnow


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored_hash.split("$", 2)
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    salt = bytes.fromhex(salt_hex)
    expected = bytes.fromhex(digest_hex)
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(actual, expected)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_auth_token(session: Session, user_id: str, kind: str = "web", ttl_hours: int = 24) -> str:
    raw_token = secrets.token_urlsafe(32)
    row = AuthToken(
        token_hash=hash_token(raw_token),
        user_id=user_id,
        kind=kind,
        expires_at=utcnow() + timedelta(hours=ttl_hours),
    )
    session.add(row)
    return raw_token


def authenticate_bearer_token(session: Session, raw_token: str | None) -> User | None:
    if not raw_token:
        return None
    token_row = session.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(raw_token)))
    if token_row is None or token_row.revoked_at is not None:
        return None
    if ensure_utc(token_row.expires_at) <= datetime.now(timezone.utc):
        return None
    return session.scalar(select(User).where(User.id == token_row.user_id))
