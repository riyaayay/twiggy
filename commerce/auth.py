from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header
from sqlalchemy import select
from sqlalchemy.orm import Session

from commerce.errors import CommerceError
from commerce.models import AuthToken, User


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2**14, 8, 1
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_str, r_str, p_str, salt_hex, dk_hex = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=32,
        )
        return hmac.compare_digest(derived, bytes.fromhex(dk_hex))
    except Exception:
        return False


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(
    session: Session,
    user_id: str,
    *,
    kind: str = "web",
    ttl_hours: int = 24 * 7,
) -> str:
    raw = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    session.add(
        AuthToken(
            token_hash=hash_token(raw),
            user_id=user_id,
            kind=kind,
            expires_at=expires,
        )
    )
    session.flush()
    return raw


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def authenticate_bearer(session: Session, authorization: str | None) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise CommerceError(
            "UNAUTHORIZED",
            "Missing or malformed Authorization bearer token.",
            status_code=401,
            suggestions=["Provide Authorization: Bearer <token> header."],
        )
    raw_token = authorization.split(" ", 1)[1].strip()
    if not raw_token:
        raise CommerceError(
            "UNAUTHORIZED",
            "Empty bearer token.",
            status_code=401,
            suggestions=["Sign in or request a token via /api/auth/login or /api/eval/token."],
        )
    tok = session.scalar(
        select(AuthToken).where(AuthToken.token_hash == hash_token(raw_token))
    )
    now = datetime.now(timezone.utc)
    if tok is None or tok.revoked_at is not None or _as_utc(tok.expires_at) <= now:
        raise CommerceError(
            "UNAUTHORIZED",
            "Invalid or expired authentication token.",
            status_code=401,
            suggestions=["Re-authenticate to obtain a fresh bearer token."],
        )
    user = session.get(User, tok.user_id)
    if user is None:
        raise CommerceError(
            "UNAUTHORIZED",
            "Authenticated user record no longer exists.",
            status_code=401,
            suggestions=["Create a new user account."],
        )
    return user


def make_current_user_dep(get_db):
    def _current_user(
        authorization: str | None = Header(default=None),
        session: Session = Depends(get_db),
    ) -> User:
        return authenticate_bearer(session, authorization)

    return _current_user
