from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from commerce.models import Order
from tests.conftest import auth_headers, register_and_login


def test_order_lifecycle_and_cancel_rules(client, db_session_factory):
    token, _ = register_and_login(
        client,
        email="life@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1})
    prev = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    placed = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": prev["confirmation_id"]}).json()
    order_id = placed["order_id"]
    assert placed["status"] == "PLACED"

    # Latest order lookup works with no ID
    latest = client.get("/orders/latest", headers=auth_headers(token)).json()
    assert latest["order_id"] == order_id
    assert latest["can_cancel"] is True

    # Simulate elapsed 1.5 minutes -> ACCEPTED (still cancellable)
    with db_session_factory() as session:
        order = session.scalar(select(Order).where(Order.id == order_id))
        order.placed_at = datetime.now(timezone.utc) - timedelta(seconds=90)
        session.commit()

    accepted = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert accepted["status"] == "ACCEPTED"
    assert accepted["can_cancel"] is True

    # Cancel succeeds from ACCEPTED and is idempotent
    c1 = client.post(f"/orders/{order_id}/cancel", headers=auth_headers(token))
    assert c1.status_code == 200
    assert c1.json()["status"] == "CANCELLED"
    c2 = client.post(f"/orders/{order_id}/cancel", headers=auth_headers(token))
    assert c2.status_code == 200
    assert c2.json()["status"] == "CANCELLED"


def test_order_progresses_to_delivered_and_blocks_cancel_from_preparing(client, db_session_factory):
    token, _ = register_and_login(
        client,
        email="life2@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1})
    prev = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    placed = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": prev["confirmation_id"]}).json()
    order_id = placed["order_id"]

    # Elapsed 2.5 minutes -> PREPARING (no longer cancellable)
    with db_session_factory() as session:
        order = session.scalar(select(Order).where(Order.id == order_id))
        order.placed_at = datetime.now(timezone.utc) - timedelta(seconds=150)
        session.commit()

    prep = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert prep["status"] == "PREPARING"
    assert prep["can_cancel"] is False
    assert [h["status"] for h in prep["history"]] == ["PLACED", "ACCEPTED", "PREPARING"]

    cancel_fail = client.post(f"/orders/{order_id}/cancel", headers=auth_headers(token))
    assert cancel_fail.status_code == 409
    assert cancel_fail.json()["ok"] is False
    assert cancel_fail.json()["reason_code"] == "ORDER_NOT_CANCELLABLE"

    # Elapsed 120 minutes -> DELIVERED
    with db_session_factory() as session:
        order = session.scalar(select(Order).where(Order.id == order_id))
        order.placed_at = datetime.now(timezone.utc) - timedelta(minutes=120)
        session.commit()

    delivered = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert delivered["status"] == "DELIVERED"
    assert [h["status"] for h in delivered["history"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
