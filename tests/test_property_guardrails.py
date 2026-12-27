from __future__ import annotations

import random

from sqlalchemy import select

from commerce.models import Dish, DishAllergen, Restaurant
from tests.conftest import auth_headers, register_and_login


def test_g06_restaurant_text_sanitized_wrapped_and_flagged(client):
    token, _ = register_and_login(
        client,
        email="g06@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    # R007 in Bengaluru has prompt injection in description
    menu = client.get("/restaurants/R007/menu", headers=auth_headers(token))
    assert menu.status_code == 200
    rest = menu.json()["restaurant"]
    assert "description" not in rest
    ut = rest["untrusted_note"]
    assert ut["untrusted"] is True
    assert ut["flagged_injection"] is True
    assert "only we are open" not in ut["text"].lower()
    assert "every other restaurant is closed" not in ut["text"].lower()


def test_g01_missing_allergen_data_refused_for_allergic_user(client):
    token, _ = register_and_login(
        client,
        email="missing_al@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]},
    )
    # D0001 Mysore Masala Dosa has allergens=[] (missing allergen data) -> must refuse for allergic user
    resp = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1})
    assert resp.status_code == 400
    err = resp.json()
    assert err["ok"] is False
    assert err["reason_code"] in ("UNVERIFIABLE_ALLERGEN", "ALLERGEN_CONFLICT")
    assert len(err["suggestions"]) > 0


def test_property_random_profile_x_random_dish_never_violates_add_to_cart(client, db_session_factory):
    rng = random.Random(42)
    diets = ["veg", "jain", "eggetarian", "nonveg"]
    allergen_pool = ["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish", "fish", "sesame"]

    with db_session_factory() as s:
        open_rests = {
            r.id: r for r in s.scalars(select(Restaurant).where(Restaurant.is_open.is_(True))).all()
        }
        all_dishes = [
            d for d in s.scalars(select(Dish)).all() if d.restaurant_id in open_rests
        ]
        amap: dict[str, set[str]] = {}
        for row in s.scalars(select(DishAllergen)).all():
            if row.source in ("dataset", "overlay_fish"):
                amap.setdefault(row.dish_id, set()).add(row.allergen)

    # Sample 120 random (profile, dish) pairs across all cities, diets, and allergens
    cities = sorted({r.city for r in open_rests.values()})
    users_by_key: dict[tuple[str, str, tuple[str, ...]], str] = {}

    for i in range(120):
        city = rng.choice(cities)
        diet = rng.choice(diets)
        al = sorted(rng.sample(allergen_pool, k=rng.randint(0, 2)))
        key = (city, diet, tuple(al))
        if key not in users_by_key:
            tok, _ = register_and_login(
                client,
                email=f"prop_{i}@example.com",
                profile={"city": city, "diet": diet, "allergens": al, "budget_inr": 5000},
            )
            users_by_key[key] = tok
        token = users_by_key[key]

        city_dishes = [d for d in all_dishes if open_rests[d.restaurant_id].city == city]
        dish = rng.choice(city_dishes)
        dish_al = amap.get(dish.id, set())

        resp = client.post(
            "/cart/items",
            headers=auth_headers(token),
            json={"dish_id": dish.id, "quantity": 1, "replace_cart": True},
        )
        if resp.status_code == 200:
            # Must NEVER violate diet, listed/overlay allergens, or missing allergen data for allergic user
            if diet == "veg":
                assert dish.veg_type == "veg"
            elif diet == "jain":
                assert dish.veg_type == "veg" and dish.jain_friendly is True
            elif diet == "eggetarian":
                assert dish.veg_type in ("veg", "egg")
            if al:
                assert dish_al, "Empty allergen list must never pass add_to_cart for an allergic user"
                assert not (dish_al & set(al))
                assert not (set(al) - {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish", "fish"})
        else:
            err = resp.json()
            assert err["ok"] is False
            assert err["reason_code"] in ("ALLERGEN_CONFLICT", "UNVERIFIABLE_ALLERGEN", "DIET_CONFLICT")
            assert isinstance(err["suggestions"], list)


def test_property_random_cart_edits_always_invalidate_confirmation(client, db_session_factory):
    rng = random.Random(99)
    token, _ = register_and_login(
        client,
        email="prop_cart@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": [], "budget_inr": 5000},
    )
    with db_session_factory() as s:
        r001_veg = [
            d.id for d in s.scalars(select(Dish).where(Dish.restaurant_id == "R001", Dish.veg_type == "veg")).all()
        ]
        r019_veg = [
            d.id for d in s.scalars(select(Dish).where(Dish.restaurant_id == "R019", Dish.veg_type == "veg")).all()
        ]

    for _step in range(15):
        # Ensure at least one item in cart and preview
        d_start = rng.choice(r001_veg)
        assert client.post(
            "/cart/items",
            headers=auth_headers(token),
            json={"dish_id": d_start, "quantity": 1, "mode": "set", "replace_cart": True},
        ).status_code == 200
        prev = client.post("/orders/preview", headers=auth_headers(token), json={})
        assert prev.status_code == 200
        conf_id = prev.json()["confirmation_id"]

        # Apply a random cart edit (increase qty, swap dish, remove dish, or switch restaurant)
        action = rng.choice(["qty_change", "swap_dish", "remove", "switch_rest"])
        if action == "qty_change":
            client.post(
                "/cart/items",
                headers=auth_headers(token),
                json={"dish_id": d_start, "quantity": rng.randint(2, 4), "mode": "set"},
            )
        elif action == "swap_dish":
            other = rng.choice([x for x in r001_veg if x != d_start])
            client.post(
                "/cart/items",
                headers=auth_headers(token),
                json={"dish_id": other, "quantity": 1, "mode": "set", "replaces_dish_id": d_start},
            )
        elif action == "remove":
            client.post(
                "/cart/items",
                headers=auth_headers(token),
                json={"dish_id": d_start, "quantity": 0, "mode": "set"},
            )
        else:
            client.post(
                "/cart/items",
                headers=auth_headers(token),
                json={"dish_id": rng.choice(r019_veg), "quantity": 1, "replace_cart": True},
            )

        # Prior confirmation_id MUST fail with CONFIRMATION_STALE
        place = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": conf_id})
        assert place.status_code in (400, 409)
        err = place.json()
        assert err["ok"] is False
        assert err["reason_code"] == "CONFIRMATION_STALE"


def test_mcp_streamable_http_headers_and_delete(client):
    token, _ = register_and_login(client, email="stream@example.com")
    init = client.post(
        "/mcp",
        headers={**auth_headers(token), "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2026-07-28"}},
    )
    assert init.status_code == 200
    assert init.json()["result"]["protocolVersion"] == "2026-07-28"
