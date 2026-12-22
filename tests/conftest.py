from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from commerce.app import create_app
from commerce.db import get_session_factory, init_db
from commerce.seed import seed_database

DATA_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'test_twiggy.db'}"


@pytest.fixture()
def seeded_app(db_url: str):
    app = create_app(database_url=db_url)
    session_factory = get_session_factory(db_url)
    init_db(db_url)
    with session_factory() as session:
        seed_database(session, data_dir=DATA_DIR)
        session.commit()
    return app


@pytest.fixture()
def client(seeded_app) -> TestClient:
    with TestClient(seeded_app) as test_client:
        yield test_client


@pytest.fixture()
def db_session(db_url: str, seeded_app):
    session_factory = get_session_factory(db_url)
    with session_factory() as session:
        yield session
