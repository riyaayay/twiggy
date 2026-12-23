from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from commerce.app import create_app
from commerce.db import get_engine, get_session_factory, init_db
from commerce.seed import seed_database

DATA_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"


@pytest.fixture(scope="session")
def _seeded_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    template_dir = tmp_path_factory.mktemp("seed_template")
    template_path = template_dir / "template.db"
    template_url = f"sqlite:///{template_path}"
    init_db(template_url)
    factory = get_session_factory(template_url)
    with factory() as session:
        seed_database(session, data_dir=DATA_DIR)
        session.commit()
    get_engine(template_url).dispose()
    return template_path


@pytest.fixture()
def db_url(tmp_path: Path, _seeded_template_db: Path) -> str:
    test_db = tmp_path / "test_twiggy.db"
    shutil.copy2(_seeded_template_db, test_db)
    url = f"sqlite:///{test_db}"
    yield url
    get_engine(url).dispose()


@pytest.fixture()
def seeded_app(db_url: str):
    return create_app(database_url=db_url)


@pytest.fixture()
def client(seeded_app) -> TestClient:
    with TestClient(seeded_app) as test_client:
        yield test_client


@pytest.fixture()
def db_session(db_url: str, seeded_app):
    session_factory = get_session_factory(db_url)
    with session_factory() as session:
        yield session
