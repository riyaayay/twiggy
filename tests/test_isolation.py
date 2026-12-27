from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def test_cross_user_isolation(client):
    token_a, _ = register_and_login(
        client,
        email="alice@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    token_b, _ = register_and_login(
        client,
        email="bob@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )

    # Alice adds D0001 (Mysore Masala Dosa at R001, Bengaluru) and previews + places
    add_a = client.post("/cart/items", headers=auth_headers(token_a), json={"dish_id": "D0001", "quantity": 1})
    assert add_a.status_code == 200

    # Bob's cart is empty
    cart_b = client.get("/cart", headers=auth_headers(token_b)).json()
    assert cart_b["lines"] == []

    prev_a = client.post("/orders/preview", headers=auth_headers(token_a), json={}).json()
    conf_id = prev_a["confirmation_id"]

    # Bob cannot place using Alice's confirmation_id
    place_b = client.post(
        "/orders",
        headers=auth_headers(token_b),
        json={"confirmation_id": conf_id},
    )
    assert place_b.status_code in (400, 403, 404)
    assert place_b.json()["ok"] is False
    assert place_b.json()["reason_code"] == "CONFIRMATION_INVALID"

    # Alice places order successfully
    place_a = client.post("/orders", headers=auth_headers(token_a), json={"confirmation_id": conf_id})
    assert place_a.status_code == 200
    order_id = place_a.json()["order_id"]

    # Bob cannot track or cancel Alice's order (must return NOT_FOUND, not leak existence)
    track_b = client.get(f"/orders/{order_id}", headers=auth_headers(token_b))
    assert track_b.status_code == 404
    assert track_b.json()["reason_code"] == "NOT_FOUND"

    cancel_b = client.post(f"/orders/{order_id}/cancel", headers=auth_headers(token_b))
    assert cancel_b.status_code == 404
    assert cancel_b.json()["reason_code"] == "NOT_FOUND"
