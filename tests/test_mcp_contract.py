from __future__ import annotations

import json

from tests.conftest import auth_headers, register_and_login


EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def _mcp_call(client, token: str | None, method: str, params: dict | None = None, req_id: int = 1):
    headers = auth_headers(token) if token else {}
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )


def test_mcp_requires_bearer_auth_and_lists_8_typed_tools(client):
    # Missing or invalid token returns HTTP 401 before any tool runs
    unauth = _mcp_call(client, None, "tools/list")
    assert unauth.status_code == 401
    bad = _mcp_call(client, "invalid-token", "tools/list")
    assert bad.status_code == 401

    token, _ = register_and_login(client, email="mcp@example.com")

    # Supports initialize handshake
    init = _mcp_call(client, token, "initialize", {"protocolVersion": "2026-07-28", "clientInfo": {"name": "test"}})
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "twiggy-genie-mcp"

    # Lists exactly 8 tools with inputSchema + outputSchema and NO user_id / address fields
    listed = _mcp_call(client, token, "tools/list")
    assert listed.status_code == 200
    tools = listed.json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == EXPECTED_TOOLS

    for tool in tools:
        assert "inputSchema" in tool
        assert "outputSchema" in tool
        props = tool["inputSchema"].get("properties", {})
        assert "user_id" not in props
        assert "address" not in props
        assert "address_text" not in props


def test_mcp_tool_calls_and_structured_error_envelope(client):
    token, _ = register_and_login(
        client,
        email="mcperr@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]},
    )

    # Successful search_restaurants via MCP
    search = _mcp_call(
        client,
        token,
        "tools/call",
        {"name": "search_restaurants", "arguments": {"query": "Dosa", "limit": 5}},
    )
    assert search.status_code == 200
    res = search.json()["result"]
    assert res["isError"] is False
    assert len(res["structuredContent"]["restaurants"]) > 0
    for entry in res["structuredContent"]["restaurants"]:
        assert "description" not in entry["restaurant"]

    # Allergen violation via MCP returns Rule 4 structured error {ok:false, reason_code, message, suggestions}
    # D0015 is Lemon Rice (Special) at R001 with ['peanut']
    bad_add = _mcp_call(
        client,
        token,
        "tools/call",
        {"name": "add_to_cart", "arguments": {"dish_id": "D0015", "quantity": 1}},
    )
    assert bad_add.status_code == 200
    err_res = bad_add.json()["result"]
    assert err_res["isError"] is True
    sc = err_res["structuredContent"]
    assert sc["ok"] is False
    assert sc["reason_code"] == "ALLERGEN_CONFLICT"
    assert isinstance(sc["message"], str) and sc["message"]
    assert isinstance(sc["suggestions"], list)
    # Text content matches structured error JSON
    parsed_text = json.loads(err_res["content"][0]["text"])
    assert parsed_text["reason_code"] == "ALLERGEN_CONFLICT"
