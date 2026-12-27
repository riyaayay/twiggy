from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for Twiggy Genie."""


DEFAULT_DB_URL = f"sqlite:///{Path(__file__).resolve().parent.parent / 'twiggy.db'}"


def create_db_engine(database_url: str | None = None) -> Engine:
    url = database_url or os.getenv("DATABASE_URL") or DEFAULT_DB_URL
    connect_args: dict[str, Any] = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(url, connect_args=connect_args, future=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    import commerce.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
