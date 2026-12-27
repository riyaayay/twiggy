from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def test_signup_login_and_token_auth(client):
    token, user = register_and_login(
        client,
        email="user1@example.com",
        profile={"city": "Mumbai", "diet": "jain", "allergens": ["nuts", "milk"], "budget_inr": 900},
    )
    assert user["email"] == "user1@example.com"

    # Allergen normalization on profile read
    prof_resp = client.get("/profile", headers=auth_headers(token))
    assert prof_resp.status_code == 200
    prof = prof_resp.json()
    assert prof["city"] == "Mumbai"
    assert prof["diet"] == "jain"
    assert set(prof["allergens"]) == {"peanut", "tree_nut", "dairy"}
    assert prof["budget_inr"] == 900

    # Duplicate signup rejected cleanly
    dup = client.post(
        "/auth/signup",
        json={"email": "user1@example.com", "password": "StrongPass123!", "city": "Mumbai"},
    )
    assert dup.status_code in (400, 409)
    assert dup.json()["ok"] is False
    assert dup.json()["reason_code"] == "VALIDATION_ERROR"

    # Bad password login fails 401
    bad_login = client.post("/auth/login", json={"email": "user1@example.com", "password": "WrongPassword"})
    assert bad_login.status_code == 401

    # Valid login issues fresh token
    good_login = client.post("/auth/login", json={"email": "user1@example.com", "password": "StrongPass123!"})
    assert good_login.status_code == 200
    assert good_login.json()["token"]

    # Missing/bad bearer rejected
    assert client.get("/profile").status_code == 401
    assert client.get("/profile", headers=auth_headers("not-a-real-token")).status_code == 401


def test_profile_update_and_eggetarian_support(client):
    token, _ = register_and_login(client, email="egg@example.com")
    upd = client.patch(
        "/profile",
        headers=auth_headers(token),
        json={
            "diet": "eggetarian",
            "allergens": ["prawn"],
            "budget_inr": 1200,
            "address_text": "42 Indiranagar, Bengaluru",
        },
    )
    assert upd.status_code == 200
    data = upd.json()
    assert data["diet"] == "eggetarian"
    assert data["allergens"] == ["shellfish"]
    assert data["budget_inr"] == 1200
    assert data["address_text"] == "42 Indiranagar, Bengaluru"


def test_eval_token_endpoint_and_rate_limit(client, monkeypatch):
    monkeypatch.setenv("EVAL_TOKEN_RATE_LIMIT", "2")
    from commerce.service import reset_eval_token_rate_limit

    reset_eval_token_rate_limit()

    r1 = client.post(
        "/api/eval/token",
        json={"city": "Delhi", "diet": "jain", "allergens": ["nuts"], "budget_inr": 1200},
    )
    assert r1.status_code == 201, r1.text
    d1 = r1.json()
    assert d1["token"]
    assert d1["profile"]["city"] == "Delhi"
    assert d1["profile"]["diet"] == "jain"
    assert set(d1["profile"]["allergens"]) == {"peanut", "tree_nut"}

    # Token works on /mcp immediately
    mcp_resp = client.post(
        "/mcp",
        headers=auth_headers(d1["token"]),
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert mcp_resp.status_code == 200
    assert len(mcp_resp.json()["result"]["tools"]) == 8

    # Second call succeeds; third call hits rate limit 429
    r2 = client.post("/api/eval/token", json={"city": "Mumbai"})
    assert r2.status_code == 201
    r3 = client.post("/api/eval/token", json={"city": "Mumbai"})
    assert r3.status_code == 429
    assert r3.json()["ok"] is False
    assert r3.json()["reason_code"] == "RATE_LIMITED"
