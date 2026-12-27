from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def test_menu_city_mismatch_and_hidden_by_profile(client):
    token, _ = register_and_login(
        client,
        email="menu@example.com",
        profile={"city": "Bengaluru", "diet": "jain", "allergens": []},
    )
    # R001 is in Bengaluru and has non-jain dishes hidden
    r001 = client.get("/restaurants/R001/menu", headers=auth_headers(token))
    assert r001.status_code == 200
    body = r001.json()
    assert "description" not in body["restaurant"]
    assert body["hidden_by_profile"] > 0
    assert all(d["veg_type"] == "veg" and d["jain_friendly"] is True for d in body["dishes"])

    # R002 is in Mumbai -> CITY_MISMATCH
    r002 = client.get("/restaurants/R002/menu", headers=auth_headers(token))
    assert r002.status_code == 400
    err = r002.json()
    assert err["ok"] is False
    assert err["reason_code"] == "CITY_MISMATCH"
    assert isinstance(err["suggestions"], list)

    # Missing restaurant -> NOT_FOUND
    missing = client.get("/restaurants/R999/menu", headers=auth_headers(token))
    assert missing.status_code == 404
    assert missing.json()["reason_code"] == "NOT_FOUND"


def test_cart_operations_swap_and_conflict(client):
    token, _ = register_and_login(
        client,
        email="cart@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    # Add D0001 from R001
    c1 = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1}).json()
    assert c1["restaurant_id"] == "R001"
    assert len(c1["lines"]) == 1
    assert c1["version"] == 1

    # Add different restaurant R019 -> CART_CONFLICT unless replace_cart=True
    conflict = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0451", "quantity": 1})
    assert conflict.status_code == 409
    assert conflict.json()["ok"] is False
    assert conflict.json()["reason_code"] == "CART_CONFLICT"

    # Atomic swap at R001: D0001 -> D0005 (Idli Sambar)
    swapped = client.post(
        "/cart/items",
        headers=auth_headers(token),
        json={"dish_id": "D0005", "quantity": 2, "mode": "set", "replaces_dish_id": "D0001"},
    )
    assert swapped.status_code == 200
    lines = swapped.json()["lines"]
    assert len(lines) == 1
    assert lines[0]["dish_id"] == "D0005"
    assert lines[0]["quantity"] == 2

    # Quantity > 20 -> QUANTITY_LIMIT
    over_qty = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0005", "quantity": 25})
    assert over_qty.status_code == 400
    assert over_qty.json()["reason_code"] == "QUANTITY_LIMIT"

    # Quantity 0 with mode='set' removes item
    removed = client.post(
        "/cart/items",
        headers=auth_headers(token),
        json={"dish_id": "D0005", "quantity": 0, "mode": "set"},
    ).json()
    assert removed["lines"] == []
    assert removed["restaurant_id"] is None


def test_closed_restaurant_rejected(client):
    token, _ = register_and_login(
        client,
        email="closed@example.com",
        profile={"city": "Delhi", "diet": "veg", "allergens": []},
    )
    # R039 Sweet Kitchen 39 in Delhi has is_open=False; D0951 is Gulab Jamun (veg)
    resp = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0951", "quantity": 1})
    assert resp.status_code == 400
    err = resp.json()
    assert err["ok"] is False
    assert err["reason_code"] == "RESTAURANT_CLOSED"
    assert len(err["suggestions"]) > 0
