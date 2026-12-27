from __future__ import annotations

from sqlalchemy import func, select

from commerce.models import Dish, DishAllergen, Restaurant
from commerce.seed import seed_database
from tests.conftest import DATASET_DIR


def test_seed_counts_and_overlays(db_session_factory):
    with db_session_factory() as session:
        total_restaurants = session.scalar(select(func.count()).select_from(Restaurant))
        open_restaurants = session.scalar(
            select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(True))
        )
        closed_restaurants = session.scalar(
            select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))
        )
        total_dishes = session.scalar(select(func.count()).select_from(Dish))
        fish_overlay_rows = session.scalar(
            select(func.count()).select_from(DishAllergen).where(DishAllergen.source == "overlay_fish")
        )
        possible_overlay_rows = session.scalar(
            select(func.count()).select_from(DishAllergen).where(DishAllergen.source == "overlay_possible")
        )

        assert total_restaurants == 120
        assert open_restaurants == 111
        assert closed_restaurants == 9
        assert total_dishes == 3000
        assert fish_overlay_rows == 93
        assert possible_overlay_rows > 0


def test_seed_is_idempotent(db_session_factory):
    with db_session_factory() as session:
        seed_database(session, DATASET_DIR)
        session.commit()
        total_restaurants = session.scalar(select(func.count()).select_from(Restaurant))
        total_dishes = session.scalar(select(func.count()).select_from(Dish))
        fish_overlay_rows = session.scalar(
            select(func.count()).select_from(DishAllergen).where(DishAllergen.source == "overlay_fish")
        )
        assert total_restaurants == 120
        assert total_dishes == 3000
        assert fish_overlay_rows == 93


def test_supabase_url_normalization_and_vercel_entrypoint_import_safety(client):
    from commerce.db import normalize_database_url

    assert (
        normalize_database_url("postgres://postgres:pw@db.xyz.supabase.co:5432/postgres")
        == "postgresql+psycopg://postgres:pw@db.xyz.supabase.co:5432/postgres"
    )
    assert (
        normalize_database_url("postgresql://postgres.ref:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres")
        == "postgresql+psycopg://postgres.ref:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres"
    )
    assert normalize_database_url("sqlite:///./twiggy.db") == "sqlite:///./twiggy.db"

    import app as root_app

    assert root_app.app.title == "Twiggy Genie Commerce API"
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True
    assert health.json()["status"] == "healthy"
