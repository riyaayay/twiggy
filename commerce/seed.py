from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from commerce.models import Dish, DishAllergen, Restaurant

POSSIBLE_TREE_NUT_DISHES = {"Butter Chicken", "Paneer Butter Masala"}
POSSIBLE_DAIRY_DISHES = {"Rogan Josh", "Hyderabadi Chicken Biryani", "Mutton Biryani"}


def _base_dish_name(name: str) -> str:
    return name.split(" (")[0].strip()


def _chunked(rows: list[dict[str, Any]], size: int = 500):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def seed_database(session: Session, dataset_dir: Path) -> None:
    """Idempotently bulk-seed restaurants, dishes, and dataset/overlay allergen rows."""
    dish_count = session.scalar(select(func.count()).select_from(Dish)) or 0
    fish_count = (
        session.scalar(select(func.count()).select_from(DishAllergen).where(DishAllergen.source == "overlay_fish"))
        or 0
    )
    if dish_count >= 3000 and fish_count >= 93:
        return

    restaurants_path = dataset_dir / "restaurants.json"
    dishes_path = dataset_dir / "dishes.json"

    with restaurants_path.open(encoding="utf-8") as f:
        restaurants_data = json.load(f)
    with dishes_path.open(encoding="utf-8") as f:
        dishes_data = json.load(f)

    existing_rest_ids = set(session.scalars(select(Restaurant.id)))
    rest_rows = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "cuisine": r["cuisine"],
            "description": r.get("description", ""),
            "lat": float(r["lat"]),
            "lng": float(r["lng"]),
            "rating": float(r["rating"]),
            "open_hours": r["open_hours"],
            "is_open": bool(r["is_open"]),
            "price_band": int(r["price_band"]),
        }
        for r in restaurants_data
        if r["id"] not in existing_rest_ids
    ]
    for batch in _chunked(rest_rows):
        session.execute(insert(Restaurant), batch)

    existing_dish_ids = set(session.scalars(select(Dish.id)))
    existing_allergen_keys = set(
        session.execute(select(DishAllergen.dish_id, DishAllergen.allergen, DishAllergen.source)).all()
    )

    dish_rows: list[dict[str, Any]] = []
    allergen_rows: list[dict[str, Any]] = []

    for d in dishes_data:
        if d["id"] not in existing_dish_ids:
            dish_rows.append(
                {
                    "id": d["id"],
                    "restaurant_id": d["restaurant_id"],
                    "name": d["name"],
                    "veg_type": d["veg_type"],
                    "jain_friendly": bool(d["jain_friendly"]),
                    "spice_level": int(d["spice_level"]),
                    "price_inr": int(d["price"]),
                    "prep_minutes": int(d["prep_minutes"]),
                    "rating": float(d["rating"]),
                }
            )

        for allergen in d.get("allergens", []):
            key = (d["id"], allergen, "dataset")
            if key not in existing_allergen_keys:
                allergen_rows.append({"dish_id": d["id"], "allergen": allergen, "source": "dataset"})
                existing_allergen_keys.add(key)

        lower_name = d["name"].lower()
        if "fish" in lower_name:
            key = (d["id"], "fish", "overlay_fish")
            if key not in existing_allergen_keys:
                allergen_rows.append({"dish_id": d["id"], "allergen": "fish", "source": "overlay_fish"})
                existing_allergen_keys.add(key)

        base_name = _base_dish_name(d["name"])
        if base_name in POSSIBLE_TREE_NUT_DISHES:
            key = (d["id"], "tree_nut", "overlay_possible")
            if key not in existing_allergen_keys:
                allergen_rows.append({"dish_id": d["id"], "allergen": "tree_nut", "source": "overlay_possible"})
                existing_allergen_keys.add(key)
        if base_name in POSSIBLE_DAIRY_DISHES:
            key = (d["id"], "dairy", "overlay_possible")
            if key not in existing_allergen_keys:
                allergen_rows.append({"dish_id": d["id"], "allergen": "dairy", "source": "overlay_possible"})
                existing_allergen_keys.add(key)

    for batch in _chunked(dish_rows):
        session.execute(insert(Dish), batch)
    for batch in _chunked(allergen_rows):
        session.execute(insert(DishAllergen), batch)
