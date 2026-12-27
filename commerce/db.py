from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for Twiggy Genie."""


DEFAULT_DB_URL = f"sqlite:///{Path(__file__).resolve().parent.parent / 'twiggy.db'}"


def normalize_database_url(url: str) -> str:
    """Normalize postgres:// or postgresql:// (Supabase/Render) to SQLAlchemy psycopg3 driver."""
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


def create_db_engine(database_url: str | None = None) -> Engine:
    raw_url = database_url or os.getenv("DATABASE_URL") or DEFAULT_DB_URL
    url = normalize_database_url(raw_url)
    connect_args: dict[str, Any] = {}
    kwargs: dict[str, Any] = {"future": True}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    else:
        # Compatible with Supabase PgBouncer Transaction Pooler (port 6543) & Direct (5432)
        if "+psycopg" in url:
            connect_args["prepare_threshold"] = None
            connect_args["connect_timeout"] = 8
            if "supabase" in url and "sslmode=" not in url:
                connect_args["sslmode"] = "require"
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = 2
        kwargs["max_overflow"] = 3
    return create_engine(url, connect_args=connect_args, **kwargs)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    import commerce.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
