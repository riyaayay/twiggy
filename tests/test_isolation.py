from __future__ import annotations


def _create_eval_headers(client, *, city="Bengaluru", diet="nonveg", allergens=None, budget=1000):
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


def test_user_a_cannot_read_or_modify_user_b_cart_or_orders(client):
    headers_a = _create_eval_headers(client, city="Bengaluru", diet="nonveg", budget=1000)
    headers_b = _create_eval_headers(client, city="Bengaluru", diet="nonveg", budget=1000)

    # User B adds D0001 (Mysore Masala Dosa at R001) and places an order
    add_b = client.post(
        "/api/cart/items",
        headers=headers_b,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert add_b.status_code == 200
    assert len(add_b.json()["lines"]) == 1

    # User A's cart is completely isolated and empty
    cart_a = client.get("/api/cart", headers=headers_a)
    assert cart_a.status_code == 200
    assert cart_a.json()["lines"] == []
    assert cart_a.json()["total_inr"] == 0

    # User A deleting D0001 from their own cart does not touch User B's cart
    del_a = client.delete("/api/cart/items/D0001", headers=headers_a)
    assert del_a.status_code == 200
    cart_b = client.get("/api/cart", headers=headers_b)
    assert len(cart_b.json()["lines"]) == 1
    assert cart_b.json()["lines"][0]["dish_id"] == "D0001"

    # User B previews and places order
    prev_b = client.post("/api/orders/preview", headers=headers_b, json={})
    assert prev_b.status_code == 200
    conf_id_b = prev_b.json()["confirmation_id"]

    # User A cannot use User B's confirmation_id to place an order
    hijack = client.post(
        "/api/orders",
        headers=headers_a,
        json={"confirmation_id": conf_id_b},
    )
    assert hijack.status_code == 400
    assert hijack.json()["ok"] is False
    assert hijack.json()["reason_code"] == "CONFIRMATION_INVALID"

    # User B places their own order
    place_b = client.post(
        "/api/orders",
        headers=headers_b,
        json={"confirmation_id": conf_id_b},
    )
    assert place_b.status_code == 201
    order_id_b = place_b.json()["order_id"]

    # User A sees zero orders in list and gets NOT_FOUND on User B's order_id
    list_a = client.get("/api/orders", headers=headers_a)
    assert list_a.status_code == 200
    assert list_a.json()["orders"] == []

    read_b_as_a = client.get(f"/api/orders/{order_id_b}", headers=headers_a)
    assert read_b_as_a.status_code == 404
    assert read_b_as_a.json()["ok"] is False
    assert read_b_as_a.json()["reason_code"] == "NOT_FOUND"
