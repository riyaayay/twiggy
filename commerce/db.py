from __future__ import annotations

import os
from functools import lru_cache
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """SQLAlchemy 2.0 declarative base for Commerce tables."""


def default_database_url() -> str:
    return os.environ.get("DATABASE_URL", "sqlite:///./twiggy.db")


@lru_cache(maxsize=16)
def get_engine(database_url: str) -> Engine:
    connect_args = (
        {"check_same_thread": False, "timeout": 15.0}
        if database_url.startswith("sqlite")
        else {}
    )
    engine = create_engine(database_url, connect_args=connect_args, future=True)
    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def get_session_factory(database_url: str) -> sessionmaker[Session]:
    engine = get_engine(database_url)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(database_url: str) -> None:
    import commerce.models  # noqa: F401

    engine = get_engine(database_url)
    Base.metadata.create_all(bind=engine)


def session_dependency(database_url: str):
    factory = get_session_factory(database_url)

    def _get_session() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    return _get_session
