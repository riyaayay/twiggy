from __future__ import annotations

from pathlib import Path
from sqlalchemy import func, select

from commerce.models import Dish, DishAllergen, Restaurant
from commerce.seed import seed_database

DATA_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"


def test_seeded_counts_and_closed_restaurants(db_session):
    rest_count = db_session.scalar(select(func.count()).select_from(Restaurant))
    dish_count = db_session.scalar(select(func.count()).select_from(Dish))
    closed_count = db_session.scalar(
        select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))
    )

    assert rest_count == 120
    assert dish_count == 3000
    assert closed_count == 9

    r001 = db_session.get(Restaurant, "R001")
    d0001 = db_session.get(Dish, "D0001")
    assert r001 is not None and r001.city == "Bengaluru" and r001.is_open is True
    assert d0001 is not None and d0001.restaurant_id == "R001" and d0001.price_inr == 343


def test_precautionary_allergen_overlay_present(db_session):
    fish_overlay = db_session.scalars(
        select(DishAllergen).where(
            DishAllergen.source == "overlay",
            DishAllergen.allergen == "fish",
        )
    ).all()
    assert len(fish_overlay) == 93

    butter_chicken_overlay = db_session.scalars(
        select(DishAllergen).where(
            DishAllergen.source == "overlay",
            DishAllergen.allergen == "tree_nut",
        )
    ).all()
    assert len(butter_chicken_overlay) > 0

    dairy_overlay = db_session.scalars(
        select(DishAllergen).where(
            DishAllergen.source == "overlay",
            DishAllergen.allergen == "dairy",
        )
    ).all()
    assert len(dairy_overlay) > 0


def test_seed_is_idempotent(db_session):
    seed_database(db_session, data_dir=DATA_DIR)
    db_session.commit()

    rest_count = db_session.scalar(select(func.count()).select_from(Restaurant))
    dish_count = db_session.scalar(select(func.count()).select_from(Dish))
    assert rest_count == 120
    assert dish_count == 3000
