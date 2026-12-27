from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def _call_tool(client, token: str, name: str, arguments: dict | None = None):
    resp = client.post(
        "/mcp",
        headers=auth_headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def test_mcp_confirmation_flow_and_stage2_over_2000(client):
    token, _ = register_and_login(
        client,
        email="mcpconf@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": [], "budget_inr": 5000},
    )

    # place_order with invalid confirmation_id fails cleanly
    bad = _call_tool(client, token, "place_order", {"confirmation_id": "fake-id"})
    assert bad["isError"] is True
    assert bad["structuredContent"]["ok"] is False
    assert bad["structuredContent"]["reason_code"] == "CONFIRMATION_INVALID"

    # Add 6x D0001 (343 * 6 = 2058 > 2000)
    added = _call_tool(client, token, "add_to_cart", {"dish_id": "D0001", "quantity": 6})
    assert added["isError"] is False
    assert added["structuredContent"]["total_inr"] == 2058

    prev = _call_tool(client, token, "preview_order", {})
    assert prev["isError"] is False
    assert prev["structuredContent"]["needs_second_confirmation"] is True
    conf1 = prev["structuredContent"]["confirmation_id"]

    # Stage 1 place_order returns NEEDS_SECOND_CONFIRMATION and a new confirmation_id
    p1 = _call_tool(client, token, "place_order", {"confirmation_id": conf1})
    assert p1["isError"] is False
    assert p1["structuredContent"]["outcome"] == "NEEDS_SECOND_CONFIRMATION"
    assert p1["structuredContent"]["order_id"] is None
    conf2 = p1["structuredContent"]["confirmation_id"]
    assert conf2 and conf2 != conf1

    # Stage 2 place_order succeeds
    p2 = _call_tool(client, token, "place_order", {"confirmation_id": conf2})
    assert p2["isError"] is False
    assert p2["structuredContent"]["outcome"] == "PLACED"
    order_id = p2["structuredContent"]["order_id"]
    assert order_id

    # Track and cancel via MCP
    tracked = _call_tool(client, token, "track_order", {"order_id": order_id})
    assert tracked["isError"] is False
    assert tracked["structuredContent"]["status"] == "PLACED"

    cancelled = _call_tool(client, token, "cancel_order", {"order_id": order_id})
    assert cancelled["isError"] is False
    assert cancelled["structuredContent"]["status"] == "CANCELLED"
