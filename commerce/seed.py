from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from commerce.models import Dish, DishAllergen, Restaurant

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_v1"


def _overlay_allergens_for_dish(name: str) -> list[str]:
    """Precautionary recipe assumptions layered over incomplete dataset allergens."""
    lower = name.lower()
    overlays: list[str] = []
    if "fish" in lower:
        overlays.append("fish")
    if lower.startswith("butter chicken") or lower.startswith("paneer butter masala"):
        overlays.append("tree_nut")
    if (
        lower.startswith("rogan josh")
        or lower.startswith("hyderabadi chicken biryani")
        or lower.startswith("mutton biryani")
    ):
        overlays.append("dairy")
    return overlays


def seed_database(session: Session, data_dir: Path = DEFAULT_DATA_DIR) -> None:
    """Idempotently seed restaurants, dishes, dataset allergens, and precautionary overlays."""
    existing_rests = session.scalar(select(func.count()).select_from(Restaurant)) or 0
    existing_dishes = session.scalar(select(func.count()).select_from(Dish)) or 0
    if existing_rests == 120 and existing_dishes == 3000:
        return

    with (data_dir / "restaurants.json").open(encoding="utf-8") as f:
        restaurants = json.load(f)
    with (data_dir / "dishes.json").open(encoding="utf-8") as f:
        dishes = json.load(f)

    for r in restaurants:
        if session.get(Restaurant, r["id"]) is None:
            session.add(
                Restaurant(
                    id=r["id"],
                    name=r["name"],
                    city=r["city"],
                    cuisine=r["cuisine"],
                    description=r["description"],
                    lat=float(r["lat"]),
                    lng=float(r["lng"]),
                    rating=float(r["rating"]),
                    open_hours=r["open_hours"],
                    is_open=bool(r["is_open"]),
                    price_band=int(r["price_band"]),
                )
            )
    session.flush()

    for d in dishes:
        if session.get(Dish, d["id"]) is None:
            session.add(
                Dish(
                    id=d["id"],
                    restaurant_id=d["restaurant_id"],
                    name=d["name"],
                    veg_type=d["veg_type"],
                    jain_friendly=bool(d["jain_friendly"]),
                    spice_level=int(d["spice_level"]),
                    price_inr=int(d["price"]),
                    prep_minutes=int(d["prep_minutes"]),
                    rating=float(d["rating"]),
                )
            )
            seen_pairs: set[tuple[str, str]] = set()
            for allergen in d.get("allergens", []):
                pair = (allergen, "dataset")
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    session.add(DishAllergen(dish_id=d["id"], allergen=allergen, source="dataset"))
            for allergen in _overlay_allergens_for_dish(d["name"]):
                pair = (allergen, "overlay")
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    session.add(DishAllergen(dish_id=d["id"], allergen=allergen, source="overlay"))

    session.flush()


def city_mean_coordinates(session: Session, city: str) -> tuple[float, float] | None:
    row = session.execute(
        select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(Restaurant.city == city)
    ).one()
    if row[0] is None or row[1] is None:
        return None
    return float(row[0]), float(row[1])
