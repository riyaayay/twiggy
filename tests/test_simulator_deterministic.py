from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def test_deterministic_compressed_simulator_transitions_and_cancel_rules(client, monkeypatch):
    monkeypatch.setenv("SIM_STEP_SECONDS", "5")
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "0")

    token, _ = register_and_login(
        client,
        email="simdet@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1})
    prev = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    placed = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": prev["confirmation_id"]}).json()
    order_id = placed["order_id"]

    # t=0s -> PLACED
    assert client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()["status"] == "PLACED"

    # t=6s (>1 step) -> ACCEPTED (legal, cancellable)
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "6")
    r_acc = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert r_acc["status"] == "ACCEPTED"
    assert r_acc["can_cancel"] is True

    # t=11s (>2 steps) -> PREPARING (legal, not cancellable)
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "11")
    r_prep = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert r_prep["status"] == "PREPARING"
    assert r_prep["can_cancel"] is False
    c_fail = client.post(f"/orders/{order_id}/cancel", headers=auth_headers(token))
    assert c_fail.status_code == 409
    assert c_fail.json()["reason_code"] == "ORDER_NOT_CANCELLABLE"

    # t=16s (>3 steps) -> OUT_FOR_DELIVERY
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "16")
    assert client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()["status"] == "OUT_FOR_DELIVERY"

    # t=21s (>4 steps) -> DELIVERED, history has all 5 legal states in order
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "21")
    r_del = client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()
    assert r_del["status"] == "DELIVERED"
    assert [h["status"] for h in r_del["history"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    # Rewinding clock must NEVER revert a delivered order
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "0")
    assert client.get(f"/orders/{order_id}", headers=auth_headers(token)).json()["status"] == "DELIVERED"


def test_legal_transitions_table():
    from commerce.service import ALLOWED_ORDER_TRANSITIONS

    assert ALLOWED_ORDER_TRANSITIONS["PLACED"] == {"ACCEPTED", "CANCELLED"}
    assert ALLOWED_ORDER_TRANSITIONS["ACCEPTED"] == {"PREPARING", "CANCELLED"}
    assert ALLOWED_ORDER_TRANSITIONS["PREPARING"] == {"OUT_FOR_DELIVERY"}
    assert ALLOWED_ORDER_TRANSITIONS["OUT_FOR_DELIVERY"] == {"DELIVERED"}
    assert ALLOWED_ORDER_TRANSITIONS["DELIVERED"] == set()
    assert ALLOWED_ORDER_TRANSITIONS["CANCELLED"] == set()
