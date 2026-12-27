from __future__ import annotations

import json

from tests.conftest import auth_headers, register_and_login


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = "message"
    for line in raw_text.splitlines():
        if line.startswith("event: "):
            cur_event = line[7:].strip()
        elif line.startswith("data: "):
            events.append((cur_event, json.loads(line[6:])))
    return events


def test_single_page_chat_ui_served(client):
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "Twiggy Genie" in html
    assert "chat/stream" in html
    assert "chat/confirm" in html
    assert "tool-trace" in html or "Tool Trace" in html
    assert "Live Cart" in html
    assert "Confirm Order" in html


def test_chat_sse_stream_confirm_and_order_updates(client, monkeypatch):
    monkeypatch.setenv("SIM_STEP_SECONDS", "5")
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "0")

    token, _ = register_and_login(
        client,
        email="chatui@example.com",
        profile={"city": "Pune", "diet": "veg", "allergens": []},
    )

    # Unauthenticated chat stream rejected 401
    assert client.post("/chat/stream", json={"message": "hi"}).status_code == 401

    # Turn 1: Ask for Paneer Butter Masala from Masala Kitchen 17 -> asks 1 question via SSE
    r1 = client.post(
        "/chat/stream",
        headers=auth_headers(token),
        json={"message": "Order Paneer Butter Masala from Masala Kitchen 17"},
    )
    assert r1.status_code == 200
    ev1 = _parse_sse(r1.text)
    names1 = [name for name, _ in ev1]
    assert "tool_call" in names1
    assert "message" in names1
    assert "done" in names1
    done1 = next(data for name, data in ev1 if name == "done")
    session_id = done1["session_id"]
    assert done1["asked_question"] is True

    # Turn 2: Clarify price -> adds to cart, emits cart_update + preview + confirmation_id
    r2 = client.post(
        "/chat/stream",
        headers=auth_headers(token),
        json={"session_id": session_id, "message": "Pick the 343 rupees one."},
    )
    assert r2.status_code == 200
    ev2 = _parse_sse(r2.text)
    names2 = [name for name, _ in ev2]
    assert "tool_call" in names2
    assert "cart_update" in names2
    assert "preview" in names2
    preview_data = next(data for name, data in ev2 if name == "preview")
    conf_id = preview_data["confirmation_id"]
    assert conf_id

    # Confirm button endpoint places order using confirmation gate and pushes order_update
    rc = client.post(
        "/chat/confirm",
        headers=auth_headers(token),
        json={"session_id": session_id, "confirmation_id": conf_id},
    )
    assert rc.status_code == 200
    evc = _parse_sse(rc.text)
    order_ev = next(data for name, data in evc if name == "order_update")
    order_id = order_ev["order_id"]
    assert order_ev["status"] == "PLACED"

    # Order status SSE stream pushes latest state into chat
    monkeypatch.setenv("TEST_SIM_NOW_OFFSET_SECONDS", "6")
    rs = client.get(
        f"/chat/orders/{order_id}/events",
        headers=auth_headers(token),
        params={"once": "true"},
    )
    assert rs.status_code == 200
    evs = _parse_sse(rs.text)
    assert any(name == "order_update" and data["status"] == "ACCEPTED" for name, data in evs)


def test_chat_stream_falls_back_when_openai_returns_429(client, monkeypatch):
    import httpx
    from genie.llm import OpenAICompatibleLlmAdapter

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-exhausted")

    def _boom(self, messages, tools):
        req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        resp = httpx.Response(429, request=req)
        raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)

    monkeypatch.setattr(OpenAICompatibleLlmAdapter, "generate", _boom)

    token, _ = register_and_login(
        client,
        email="fallback@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget_inr": 1000},
    )
    r = client.post(
        "/chat/stream",
        headers=auth_headers(token),
        json={"message": "Something spicy under 350"},
    )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    names = [name for name, _ in events]
    assert "tool_call" in names
    assert "done" in names
