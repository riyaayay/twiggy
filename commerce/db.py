from __future__ import annotations

import os
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for Twiggy Genie."""


DEFAULT_DB_URL = f"sqlite:///{Path(__file__).resolve().parent.parent / 'twiggy.db'}"


def _preferred_pg_scheme() -> str:
    try:
        from psycopg import pq  # noqa: F401

        return "postgresql+psycopg"
    except Exception:
        try:
            import pg8000  # noqa: F401

            return "postgresql+pg8000"
        except Exception:
            return "postgresql+psycopg"


def normalize_database_url(url: str) -> str:
    """Normalize postgres:// or postgresql:// (Supabase/Render) to an available driver."""
    cleaned = url.strip()
    scheme = _preferred_pg_scheme()
    if cleaned.startswith("postgres://"):
        return f"{scheme}://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return f"{scheme}://" + cleaned[len("postgresql://") :]
    if cleaned.startswith("postgresql+psycopg://") and scheme != "postgresql+psycopg":
        return f"{scheme}://" + cleaned[len("postgresql+psycopg://") :]
    return cleaned


def create_db_engine(database_url: str | None = None) -> Engine:
    raw_url = database_url or os.getenv("DATABASE_URL") or DEFAULT_DB_URL
    url = normalize_database_url(raw_url)
    connect_args: dict[str, Any] = {}
    kwargs: dict[str, Any] = {"future": True}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    else:
        if "+pg8000" in url:
            parsed = urlsplit(url)
            q = parse_qs(parsed.query)
            sslmode = (q.get("sslmode") or [""])[0].lower()
            if "supabase" in url or sslmode in ("require", "verify-ca", "verify-full"):
                connect_args["ssl_context"] = ssl.create_default_context()
            connect_args["timeout"] = 8
            # pg8000 rejects libpq query parameters like sslmode=require in the URL
            url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        elif "+psycopg" in url:
            # Compatible with Supabase PgBouncer Transaction Pooler (port 6543) & Direct (5432)
            connect_args["prepare_threshold"] = None
            connect_args["connect_timeout"] = 8
            if "supabase" in url and "sslmode=" not in url:
                connect_args["sslmode"] = "require"
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 2
        kwargs["max_overflow"] = 3
    engine = create_engine(url, connect_args=connect_args, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _enable_sqlite_fk(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    import commerce.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
