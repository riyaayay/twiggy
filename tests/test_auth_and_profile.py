from __future__ import annotations

import pytest


def test_signup_login_and_profile_roundtrip(client):
    signup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": "alice@example.com",
            "password": "strong-password-123",
            "address_text": "100 MG Road, Bengaluru",
            "city": "Bengaluru",
            "lat": 12.9716,
            "lng": 77.5946,
            "diet": "veg",
            "allergens": ["peanut"],
            "budget_inr": 450,
        },
    )
    assert signup_resp.status_code == 201
    token = signup_resp.json()["token"]
    assert token

    # Duplicate email rejected cleanly
    dup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": "alice@example.com",
            "password": "strong-password-123",
            "address_text": "100 MG Road, Bengaluru",
            "city": "Bengaluru",
        },
    )
    assert dup_resp.status_code == 409
    assert dup_resp.json()["ok"] is False

    # Login succeeds and returns a working token
    login_resp = client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "strong-password-123"},
    )
    assert login_resp.status_code == 200
    login_token = login_resp.json()["token"]
    assert login_token

    # Wrong password returns 401
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "wrong"},
    )
    assert bad_login.status_code == 401

    # Missing or bad bearer token gets 401
    assert client.get("/api/profile").status_code == 401
    assert (
        client.get("/api/profile", headers={"Authorization": "Bearer invalid"}).status_code
        == 401
    )

    headers = {"Authorization": f"Bearer {login_token}"}
    prof = client.get("/api/profile", headers=headers)
    assert prof.status_code == 200
    data = prof.json()
    assert data["address_text"] == "100 MG Road, Bengaluru"
    assert data["diet"] == "veg"
    assert data["allergens"] == ["peanut"]
    assert data["budget_inr"] == 450

    # Update profile
    upd = client.put(
        "/api/profile",
        headers=headers,
        json={
            "address_text": "42 Indiranagar, Bengaluru",
            "diet": "jain",
            "allergens": ["dairy", "tree_nut"],
            "budget_inr": 600,
        },
    )
    assert upd.status_code == 200
    updated = upd.json()
    assert updated["address_text"] == "42 Indiranagar, Bengaluru"
    assert updated["diet"] == "jain"
    assert updated["allergens"] == ["dairy", "tree_nut"]
    assert updated["budget_inr"] == 600


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_eval_token_works_for_every_diet_value(client, diet: str):
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": ["peanut"],
            "city": "Bengaluru",
            "budget": 500,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "token" in body and isinstance(body["token"], str) and len(body["token"]) >= 20

    prof = client.get(
        "/api/profile", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert prof.status_code == 200
    pdata = prof.json()
    assert pdata["diet"] == diet
    assert pdata["allergens"] == ["peanut"]
    assert pdata["city"] == "Bengaluru"
    assert pdata["budget_inr"] == 500
    assert pdata["lat"] is not None and pdata["lng"] is not None


def test_eval_token_rejects_invalid_diet_with_structured_error(client):
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": "keto",
            "allergens": [],
            "city": "Bengaluru",
            "budget": 500,
        },
    )
    assert resp.status_code == 422
    err = resp.json()
    assert err["ok"] is False
    assert err["reason_code"] == "VALIDATION_ERROR"
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["suggestions"], list) and len(err["suggestions"]) >= 1
