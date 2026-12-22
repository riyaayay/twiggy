from __future__ import annotations

from commerce.models import Restaurant


def _eval_headers(client, *, city="Bengaluru", diet="veg", allergens=None, budget=1000):
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_closed_restaurants_reject_cart_and_orders(client, db_session):
    headers = _eval_headers(client, city="Bengaluru", diet="veg", budget=1000)

    # R091 (Sweet Junction 91, Bengaluru) is closed in dataset; D2269 is Chilli Paneer (Special)
    add_closed = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D2269", "quantity": 1, "mode": "add"},
    )
    assert add_closed.status_code == 400
    err = add_closed.json()
    assert err["ok"] is False
    assert err["reason_code"] == "RESTAURANT_CLOSED"
    assert isinstance(err["suggestions"], list) and len(err["suggestions"]) > 0

    # Also test closing a restaurant AFTER preview_order must reject place_order
    add_open = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert add_open.status_code == 200
    prev = client.post("/api/orders/preview", headers=headers, json={})
    assert prev.status_code == 200
    conf_id = prev.json()["confirmation_id"]

    # Simulate restaurant closing before order placement
    r001 = db_session.get(Restaurant, "R001")
    r001.is_open = False
    db_session.commit()

    place_closed = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": conf_id},
    )
    assert place_closed.status_code == 400
    assert place_closed.json()["ok"] is False
    assert place_closed.json()["reason_code"] == "RESTAURANT_CLOSED"


def test_menu_filtering_city_mismatch_and_cart_operations(client):
    headers = _eval_headers(client, city="Bengaluru", diet="veg", allergens=["peanut"], budget=1000)

    # R001 menu hides nonveg (Chettinad Chicken) and peanut (Lemon Rice)
    menu = client.get("/api/restaurants/R001/menu", headers=headers)
    assert menu.status_code == 200
    mdata = menu.json()
    assert "description" not in mdata["restaurant"]
    assert mdata["hidden_by_profile"] > 0
    for d in mdata["dishes"]:
        assert d["veg_type"] == "veg"
        assert "peanut" not in d["listed_allergens"]

    # Cross-city menu returns CITY_MISMATCH
    wrong_city = client.get("/api/restaurants/R002/menu", headers=headers)
    assert wrong_city.status_code == 400
    assert wrong_city.json()["reason_code"] == "CITY_MISMATCH"

    # Cart single-restaurant conflict and replace_cart
    r1 = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert r1.status_code == 200

    # Adding from another open Bengaluru restaurant (R007, D0153 Fruit Custard) fails without replace_cart
    conflict = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0153", "quantity": 1, "mode": "add"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["reason_code"] == "CART_CONFLICT"

    # With replace_cart=True, switches cleanly
    replaced = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0153", "quantity": 2, "mode": "add", "replace_cart": True},
    )
    assert replaced.status_code == 200
    assert replaced.json()["restaurant_id"] == "R007"
    assert replaced.json()["lines"][0]["quantity"] == 2
    assert replaced.json()["total_inr"] == 296

    # Quantity limit > 20 fails with QUANTITY_LIMIT
    too_many = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0153", "quantity": 21, "mode": "set"},
    )
    assert too_many.status_code == 400
    assert too_many.json()["reason_code"] == "QUANTITY_LIMIT"

    # Set quantity=0 removes line
    removed = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0153", "quantity": 0, "mode": "set"},
    )
    assert removed.status_code == 200
    assert removed.json()["lines"] == []
    assert removed.json()["restaurant_id"] is None
