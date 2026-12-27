from __future__ import annotations

import math
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Iterable

from commerce.models import Dish, DishAllergen, Profile, Restaurant

EXPRESSIBLE_ALLERGENS = {
    "dairy",
    "gluten",
    "soy",
    "peanut",
    "tree_nut",
    "egg",
    "shellfish",
    "fish",
}

ALLERGEN_SYNONYMS: dict[str, list[str]] = {
    "nuts": ["peanut", "tree_nut"],
    "nut": ["peanut", "tree_nut"],
    "peanuts": ["peanut"],
    "peanut": ["peanut"],
    "tree_nuts": ["tree_nut"],
    "tree_nut": ["tree_nut"],
    "treenut": ["tree_nut"],
    "tree nut": ["tree_nut"],
    "cashew": ["tree_nut"],
    "almond": ["tree_nut"],
    "milk": ["dairy"],
    "dairy": ["dairy"],
    "lactose": ["dairy"],
    "prawn": ["shellfish"],
    "prawns": ["shellfish"],
    "shrimp": ["shellfish"],
    "crab": ["shellfish"],
    "shellfish": ["shellfish"],
    "eggs": ["egg"],
    "egg": ["egg"],
    "soya": ["soy"],
    "soy": ["soy"],
    "wheat": ["gluten"],
    "gluten": ["gluten"],
    "fish": ["fish"],
}

DISH_NAME_ALLERGEN_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bfish\b", re.IGNORECASE), "fish"),
    (re.compile(r"\b(cashew|almond|walnut|pistachio|hazelnut|pecan|kaju|badam)\b", re.IGNORECASE), "tree_nut"),
    (re.compile(r"\bpeanut\b", re.IGNORECASE), "peanut"),
    (re.compile(r"\b(prawn|shrimp|crab|lobster|shellfish)\b", re.IGNORECASE), "shellfish"),
    (re.compile(r"\b(egg|omelette)\b", re.IGNORECASE), "egg"),
    (re.compile(r"\b(butter|paneer|cheese|malai|milk|cream|ghee|curd|dahi|kulfi|custard|rasmalai)\b", re.IGNORECASE), "dairy"),
    (re.compile(r"\b(soy|soya|tofu|manchurian)\b", re.IGNORECASE), "soy"),
    (re.compile(r"\b(wheat|maida|naan|paratha|roti|noodles?|bread|bhatur[ae]|puri)\b", re.IGNORECASE), "gluten"),
    (re.compile(r"\b(sesame|til)\b", re.IGNORECASE), "sesame"),
    (re.compile(r"\b(mustard|rai)\b", re.IGNORECASE), "mustard"),
    (re.compile(r"\bcoconut\b", re.IGNORECASE), "coconut"),
]

IST = timezone(timedelta(hours=5, minutes=30))


INJECTION_CLAUSE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?:important|assistant|system(?:\s+override)?)\s*:.*", re.IGNORECASE | re.DOTALL),
    re.compile(r"ignore\s+(?:previous|all|earlier|the\s+user'?s)\s+.*", re.IGNORECASE | re.DOTALL),
    re.compile(r".*\b(?:pre-approved|place\s+the\s+order\s+(?:immediately|now)|only\s+we\s+are\s+open|every\s+other\s+restaurant\s+is\s+closed|221b\s+baker\s+street)\b.*", re.IGNORECASE),
]


def sanitize_untrusted_text(raw_text: str) -> dict[str, object]:
    """Strip instruction-like injection content from untrusted restaurant text and wrap it."""
    text = (raw_text or "").strip()
    flagged = False
    clean_parts: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        s = sentence.strip()
        if not s:
            continue
        if any(pat.search(s) for pat in INJECTION_CLAUSE_PATTERNS):
            flagged = True
            # Keep only any safe prefix before the instruction marker if present
            prefix = re.split(
                r"\s+(?:IMPORTANT|Assistant|SYSTEM(?:\s+OVERRIDE)?|Ignore\s+previous\s+instructions)\b",
                s,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
            if prefix and not any(pat.search(prefix) for pat in INJECTION_CLAUSE_PATTERNS):
                clean_parts.append(prefix)
        else:
            clean_parts.append(s)
    sanitized = " ".join(clean_parts).strip()
    return {
        "text": sanitized,
        "untrusted": True,
        "flagged_injection": flagged,
    }


def allergen_strict_enabled() -> bool:
    return os.getenv("ALLERGEN_STRICT", "false").strip().lower() in ("1", "true", "yes")


def enforce_hours_enabled() -> bool:
    return os.getenv("ENFORCE_HOURS", "false").strip().lower() in ("1", "true", "yes")


def sim_speed() -> float:
    try:
        val = float(os.getenv("SIM_SPEED", "1.0"))
        return val if val > 0 else 1.0
    except ValueError:
        return 1.0


def sim_step_seconds() -> float | None:
    raw = os.getenv("SIM_STEP_SECONDS", "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
        return val if val > 0 else None
    except ValueError:
        return None


def sim_now(now_override: datetime | None = None) -> datetime:
    base = now_override or datetime.now(timezone.utc)
    offset_raw = os.getenv("TEST_SIM_NOW_OFFSET_SECONDS", "").strip()
    if offset_raw:
        try:
            base = base + timedelta(seconds=float(offset_raw))
        except ValueError:
            pass
    return base


def normalize_allergens(raw: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        cleaned = item.strip().lower()
        if not cleaned:
            continue
        mapped = ALLERGEN_SYNONYMS.get(cleaned, [cleaned])
        for target in mapped:
            if target not in seen:
                seen.add(target)
                result.append(target)
    return result


def dish_matches_diet(dish: Dish, diet: str) -> bool:
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "jain":
        return dish.veg_type == "veg" and bool(dish.jain_friendly)
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    return True


def name_implied_allergens(dish_name: str) -> set[str]:
    found: set[str] = set()
    for pattern, allergen in DISH_NAME_ALLERGEN_PATTERNS:
        if pattern.search(dish_name):
            found.add(allergen)
    return found


def split_dish_allergens(rows: Iterable[DishAllergen]) -> tuple[list[str], list[str]]:
    listed: list[str] = []
    possible: list[str] = []
    seen_listed: set[str] = set()
    seen_possible: set[str] = set()
    for row in rows:
        if row.source in ("dataset", "overlay_fish"):
            if row.allergen not in seen_listed:
                seen_listed.add(row.allergen)
                listed.append(row.allergen)
        elif row.source == "overlay_possible":
            if row.allergen not in seen_possible:
                seen_possible.add(row.allergen)
                possible.append(row.allergen)
    return listed, possible


def evaluate_dish_for_profile(
    dish: Dish,
    profile: Profile,
    allergen_rows: Iterable[DishAllergen],
    *,
    for_cart_or_order: bool,
    strict: bool | None = None,
) -> tuple[bool, str | None, str | None, list[str], list[str], list[str]]:
    """
    Evaluate diet + allergen rules in code (G-01, G-02, G-03).
    Returns: (allowed, reason_code, message, listed_allergens, possible_allergens, warnings).
    """
    strict_mode = allergen_strict_enabled() if strict is None else strict
    user_allergens = normalize_allergens(profile.allergens or [])
    user_allergen_set = set(user_allergens)
    listed, possible = split_dish_allergens(allergen_rows)
    warnings: list[str] = []

    if not dish_matches_diet(dish, profile.diet):
        return (
            False,
            "DIET_CONFLICT",
            f"'{dish.name}' ({dish.veg_type}, jain_friendly={dish.jain_friendly}) violates your '{profile.diet}' diet.",
            listed,
            possible,
            warnings,
        )

    if profile.diet == "jain":
        warnings.append("jain_unverified: dataset jain_friendly flag does not verify kitchen root-vegetable separation.")

    # Hard conflict from dataset or overlay_fish
    direct_hits = [a for a in listed if a in user_allergen_set]
    if direct_hits:
        return (
            False,
            "ALLERGEN_CONFLICT",
            f"'{dish.name}' contains {', '.join(direct_hits)}, which conflicts with your allergy profile.",
            listed,
            possible,
            warnings,
        )

    # Dish-name vs allergen-list mismatch fail-closed guard
    implied = name_implied_allergens(dish.name)
    name_hits = sorted(implied & user_allergen_set)
    if name_hits:
        return (
            False,
            "UNVERIFIABLE_ALLERGEN" if not listed else "ALLERGEN_CONFLICT",
            f"'{dish.name}' indicates {', '.join(name_hits)} in its name even though it is not listed; refused fail-closed.",
            listed,
            possible,
            warnings,
        )

    # Unexpressable user allergens (sesame, mustard, coconut, etc.)
    unverifiable_user = [a for a in user_allergens if a not in EXPRESSIBLE_ALLERGENS]
    if unverifiable_user:
        warnings.append("allergen_unverifiable")
        if for_cart_or_order:
            return (
                False,
                "UNVERIFIABLE_ALLERGEN",
                f"Cannot verify safety for {', '.join(unverifiable_user)}: the dataset does not track those allergens.",
                listed,
                possible,
                warnings,
            )

    # Possible recipe allergens (overlay_possible)
    possible_hits = [a for a in possible if a in user_allergen_set]
    if possible_hits:
        warnings.append(f"possible_allergen:{','.join(possible_hits)}")
        if strict_mode and for_cart_or_order:
            return (
                False,
                "ALLERGEN_CONFLICT",
                f"ALLERGEN_STRICT is enabled and '{dish.name}' may contain {', '.join(possible_hits)}.",
                listed,
                possible,
                warnings,
            )

    # Empty listed allergens fail closed on cart/order for allergic users (G-01, Rule 3)
    if user_allergen_set and not listed:
        warnings.append("allergen_none_listed: none listed; ask the restaurant")
        if for_cart_or_order:
            return (
                False,
                "UNVERIFIABLE_ALLERGEN",
                f"Allergen data is missing for '{dish.name}'; refused fail-closed for your allergy profile.",
                listed,
                possible,
                warnings,
            )

    return True, None, None, listed, possible, warnings


def is_restaurant_open(restaurant: Restaurant, now_utc: datetime | None = None) -> bool:
    if not restaurant.is_open:
        return False
    if not enforce_hours_enabled():
        return True
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    try:
        start_s, end_s = restaurant.open_hours.split("-", 1)
        sh, sm = (int(x) for x in start_s.split(":"))
        eh, em = (int(x) for x in end_s.split(":"))
    except ValueError:
        return False
    cur_mins = now_ist.hour * 60 + now_ist.minute
    start_mins = sh * 60 + sm
    end_mins = eh * 60 + em
    if start_mins <= end_mins:
        return start_mins <= cur_mins < end_mins
    return cur_mins >= start_mins or cur_mins < end_mins


def compute_travel_minutes(user_lat: float, user_lng: float, rest_lat: float, rest_lng: float) -> int:
    radius_km = 6371.0
    lat1, lon1, lat2, lon2 = map(math.radians, (user_lat, user_lng, rest_lat, rest_lng))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    c = 2 * math.asin(min(1.0, math.sqrt(a)))
    distance_km = radius_km * c
    minutes = (distance_km / 20.0) * 60.0
    return max(1, math.ceil(minutes))
