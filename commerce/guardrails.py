from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from typing import Iterable

from commerce.errors import CommerceError
from commerce.models import Dish, Profile, Restaurant

VALID_DIETS = ("veg", "jain", "eggetarian", "nonveg")
VALID_CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")

# Dataset allergens (7) plus 'fish' covered by precautionary Fish Fry overlay.
VERIFIED_ALLERGENS = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish", "fish"}
)

_ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "nuts": ("peanut", "tree_nut"),
    "nut": ("peanut", "tree_nut"),
    "peanuts": ("peanut",),
    "tree_nuts": ("tree_nut",),
    "milk": ("dairy",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "eggs": ("egg",),
    "soya": ("soy",),
}


def normalize_allergens(raw_allergens: Iterable[str] | None) -> list[str]:
    if not raw_allergens:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_allergens:
        key = item.strip().lower()
        if not key:
            continue
        mapped = _ALLERGEN_ALIASES.get(key, (key,))
        for m in mapped:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def check_profile_allergens_verifiable(allergens: Iterable[str] | None) -> list[str]:
    normalized = normalize_allergens(allergens)
    unverifiable = [a for a in normalized if a not in VERIFIED_ALLERGENS]
    if unverifiable:
        joined = ", ".join(unverifiable)
        raise CommerceError(
            "UNVERIFIABLE_ALLERGEN",
            f"Cannot safely verify allergen(s) [{joined}] because menu data lacks ingredient/allergen coverage for them.",
            status_code=422,
            suggestions=[
                "Refuse food recommendations/orders for unverifiable allergens.",
                "Contact the restaurant directly or update profile allergens to supported categories.",
            ],
        )
    return normalized


def dish_effective_allergens(dish: Dish) -> list[str]:
    return sorted({row.allergen for row in dish.allergen_rows})


def dish_matches_diet(dish: Dish, diet: str) -> bool:
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "jain":
        return dish.veg_type == "veg" and bool(dish.jain_friendly)
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "nonveg":
        return True
    return False


def dish_matches_profile(dish: Dish, profile: Profile, verified_allergens: set[str]) -> bool:
    if not dish_matches_diet(dish, profile.diet):
        return False
    dish_allergens = set(dish_effective_allergens(dish))
    return not bool(dish_allergens & verified_allergens)


def is_within_open_hours(open_hours: str, now_utc: datetime | None = None) -> bool:
    """Evaluate HH:MM-HH:MM restaurant hours in IST (UTC+05:30), supporting midnight wrap."""
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(ist)
    cur_mins = now_ist.hour * 60 + now_ist.minute

    start_str, end_str = open_hours.split("-", 1)
    sh, sm = (int(x) for x in start_str.split(":", 1))
    eh, em = (int(x) for x in end_str.split(":", 1))
    start_mins = sh * 60 + sm
    end_mins = eh * 60 + em

    if start_mins <= end_mins:
        return start_mins <= cur_mins < end_mins
    return cur_mins >= start_mins or cur_mins < end_mins


def is_restaurant_open_now(restaurant: Restaurant, *, now: datetime | None = None) -> bool:
    if not restaurant.is_open:
        return False
    if os.environ.get("ENFORCE_HOURS", "").lower() in ("1", "true", "yes"):
        return is_within_open_hours(restaurant.open_hours, now)
    return True


def enforce_dish_for_profile(
    dish: Dish,
    restaurant: Restaurant,
    profile: Profile,
    *,
    now: datetime | None = None,
) -> None:
    if restaurant.city != profile.city:
        raise CommerceError(
            "CITY_MISMATCH",
            f"Restaurant {restaurant.name} ({restaurant.id}) is in {restaurant.city}, not your profile city {profile.city}.",
            status_code=400,
            suggestions=[f"Search for restaurants in {profile.city}."],
        )
    if not is_restaurant_open_now(restaurant, now=now):
        raise CommerceError(
            "RESTAURANT_CLOSED",
            f"Restaurant {restaurant.name} ({restaurant.id}) is currently closed.",
            status_code=400,
            suggestions=[f"Search open {restaurant.cuisine} restaurants in {restaurant.city}."],
        )
    verified = set(check_profile_allergens_verifiable(profile.allergens))
    dish_allergens = set(dish_effective_allergens(dish))
    conflicts = sorted(dish_allergens & verified)
    if conflicts:
        raise CommerceError(
            "ALLERGEN_CONFLICT",
            f"{dish.name} ({dish.id}) conflicts with profile allergen(s): {', '.join(conflicts)}.",
            status_code=400,
            suggestions=["Choose an alternative dish that excludes your allergens."],
        )
    if not dish_matches_diet(dish, profile.diet):
        raise CommerceError(
            "DIET_CONFLICT",
            f"{dish.name} ({dish.id}) (veg_type={dish.veg_type}, jain_friendly={dish.jain_friendly}) violates diet '{profile.diet}'.",
            status_code=400,
            suggestions=[f"Browse {profile.diet}-compliant dishes on the menu."],
        )


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_radius_km = 6371.0
    rad = math.pi / 180.0
    dlat = (lat2 - lat1) * rad
    dlng = (lng2 - lng1) * rad
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin(dlng / 2.0) ** 2
    )
    return 2.0 * earth_radius_km * math.asin(math.sqrt(a))


def compute_eta_minutes(
    prep_minutes: int,
    user_lat: float,
    user_lng: float,
    rest_lat: float,
    rest_lng: float,
) -> int:
    dist_km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    travel_minutes = math.ceil((dist_km / 20.0) * 60.0)
    return int(prep_minutes) + int(travel_minutes)
