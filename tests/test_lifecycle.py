from __future__ import annotations

from datetime import datetime, timedelta, timezone

from commerce import service
from commerce.guardrails import is_within_open_hours
from commerce.models import Order, Profile, User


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


def _place_d0001_order(client, headers) -> str:
    add = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert add.status_code == 200
    prev = client.post("/api/orders/preview", headers=headers, json={})
    assert prev.status_code == 200
    place = client.post(
        "/api/orders",
        headers=headers,
        json={"confirmation_id": prev.json()["confirmation_id"]},
    )
    assert place.status_code == 201
    return place.json()["order_id"]


def test_order_lifecycle_progression_and_cancel_rules(client, db_session):
    headers = _eval_headers(client, city="Bengaluru", diet="veg", budget=1000)
    order_id = _place_d0001_order(client, headers)

    order = db_session.get(Order, order_id)
    assert order is not None
    user = db_session.get(User, order.user_id)
    assert user is not None

    placed_at = order.placed_at
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)

    # At +0s: PLACED, cancellable
    t0 = service.track_order(db_session, user, order_id, now=placed_at)
    assert t0.status == "PLACED"
    assert t0.can_cancel is True

    # At +61s: ACCEPTED, still cancellable
    t1 = service.track_order(db_session, user, order_id, now=placed_at + timedelta(minutes=1, seconds=1))
    assert t1.status == "ACCEPTED"
    assert t1.can_cancel is True

    # At +121s: PREPARING, NOT cancellable
    t2 = service.track_order(db_session, user, order_id, now=placed_at + timedelta(minutes=2, seconds=1))
    assert t2.status == "PREPARING"
    assert t2.can_cancel is False

    # Cancel during PREPARING fails with ORDER_NOT_CANCELLABLE
    try:
        service.cancel_order(
            db_session, user, order_id, now=placed_at + timedelta(minutes=2, seconds=1)
        )
        assert False, "Expected ORDER_NOT_CANCELLABLE"
    except Exception as exc:
        assert getattr(exc, "reason_code", None) == "ORDER_NOT_CANCELLABLE"

    # At +prep_minutes (10m for D0001): OUT_FOR_DELIVERY
    t3 = service.track_order(db_session, user, order_id, now=placed_at + timedelta(minutes=10))
    assert t3.status == "OUT_FOR_DELIVERY"
    assert t3.can_cancel is False

    # At +eta_minutes: DELIVERED, history has all 5 forward states
    t4 = service.track_order(
        db_session, user, order_id, now=placed_at + timedelta(minutes=order.eta_minutes)
    )
    assert t4.status == "DELIVERED"
    assert t4.can_cancel is False
    assert [ev.status for ev in t4.history] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]


def test_cancel_succeeds_in_placed_or_accepted_and_is_idempotent(client):
    headers = _eval_headers(client, city="Bengaluru", diet="veg", budget=1000)
    order_id = _place_d0001_order(client, headers)

    # Track latest order via HTTP endpoint (order_id omitted)
    latest = client.get("/api/orders/latest/track", headers=headers)
    assert latest.status_code == 200
    assert latest.json()["order_id"] == order_id
    assert latest.json()["can_cancel"] is True

    # Cancel via HTTP
    c1 = client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    assert c1.status_code == 200
    assert c1.json()["status"] == "CANCELLED"
    assert c1.json()["cancelled_at"] is not None

    # Second cancel returns existing cancellation without error
    c2 = client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    assert c2.status_code == 200
    assert c2.json()["status"] == "CANCELLED"
    assert c2.json()["cancelled_at"] == c1.json()["cancelled_at"]

    # Another user gets NOT_FOUND
    other_headers = _eval_headers(client, city="Bengaluru", diet="veg", budget=1000)
    other_cancel = client.post(f"/api/orders/{order_id}/cancel", headers=other_headers)
    assert other_cancel.status_code == 404
    assert other_cancel.json()["reason_code"] == "NOT_FOUND"


def test_sim_speed_scales_lifecycle_and_open_hours_handles_midnight_wrap(client, db_session, monkeypatch):
    monkeypatch.setenv("SIM_SPEED", "60")
    headers = _eval_headers(client, city="Bengaluru", diet="veg", budget=1000)
    order_id = _place_d0001_order(client, headers)
    order = db_session.get(Order, order_id)
    user = db_session.get(User, order.user_id)
    placed_at = order.placed_at
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)

    # At 60x speed, 2 real seconds = 120 simulated seconds -> PREPARING
    t = service.track_order(db_session, user, order_id, now=placed_at + timedelta(seconds=2))
    assert t.status == "PREPARING"

    # IST (UTC+05:30) midnight-wrapping hours 18:00-02:00
    # 20:00 UTC = 01:30 IST (open)
    assert is_within_open_hours("18:00-02:00", datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)) is True
    # 21:00 UTC = 02:30 IST (closed)
    assert is_within_open_hours("18:00-02:00", datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)) is False
    # 13:00 UTC = 18:30 IST (open)
    assert is_within_open_hours("18:00-02:00", datetime(2026, 12, 22, 13, 0, tzinfo=timezone.utc)) is True
    # Standard daytime 10:00-23:00: 04:00 UTC = 09:30 IST (closed)
    assert is_within_open_hours("10:00-23:00", datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)) is False

    # When ENFORCE_HOURS=true, adding from R001 (10:00-23:00 IST) at 09:30 IST fails with RESTAURANT_CLOSED
    monkeypatch.setenv("ENFORCE_HOURS", "true")
    profile = db_session.get(Profile, user.id)
    assert profile is not None
    # Verify via direct guardrails helper / env toggle in service
    assert service.is_restaurant_open_now(order_rest := db_session.get(service.Restaurant, "R001"), now=datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)) is False
    assert service.is_restaurant_open_now(order_rest, now=datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)) is True
