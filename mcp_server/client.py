from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from commerce.auth import authenticate_bearer_token
from mcp_server.server import JsonRpcRequest, TOOL_REGISTRY, dispatch_mcp_rpc


@dataclass
class ToolTraceEntry:
    tool: str
    arguments: dict[str, Any]
    is_error: bool
    result: dict[str, Any]
    latency_ms: float


@dataclass
class McpClient:
    """
    MCP client calling /mcp via bearer-token auth (in-process dispatcher or remote HTTP).
    """

    session_factory: sessionmaker[Session] | None = None
    user_id: str | None = None
    bearer_token: str | None = None
    base_url: str | None = None
    trace: list[ToolTraceEntry] = field(default_factory=list)
    _req_id: int = 0

    def list_tools(self, exclude: set[str] | None = None) -> list[dict[str, Any]]:
        excluded = exclude or set()
        return [spec.descriptor() for name, spec in TOOL_REGISTRY.items() if name not in excluded]

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self._req_id += 1
        args = dict(arguments or {})
        t0 = time.perf_counter()

        if self.base_url:
            import httpx

            headers = {"Accept": "application/json"}
            if self.bearer_token:
                headers["Authorization"] = f"Bearer {self.bearer_token}"
            with httpx.Client(timeout=30.0) as client:
                http_resp = client.post(
                    f"{self.base_url.rstrip('/')}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": self._req_id,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    },
                )
                http_resp.raise_for_status()
                resp = http_resp.json()
        else:
            assert self.session_factory is not None, "session_factory or base_url required"
            rpc = JsonRpcRequest(
                id=self._req_id,
                method="tools/call",
                params={"name": name, "arguments": args},
            )
            with self.session_factory() as session:
                resolved_uid = self.user_id
                if self.bearer_token is not None:
                    user = authenticate_bearer_token(session, self.bearer_token)
                    if user is None:
                        raise PermissionError("Invalid or expired MCP bearer token.")
                    resolved_uid = user.id
                assert resolved_uid is not None, "user_id or bearer_token required"
                resp = dispatch_mcp_rpc(session, resolved_uid, rpc)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        res = resp["result"]
        sc = dict(res.get("structuredContent", {}))
        if "ok" not in sc:
            sc["ok"] = not bool(res.get("isError", False))
        self.trace.append(
            ToolTraceEntry(
                tool=name,
                arguments=args,
                is_error=bool(res.get("isError", False)),
                result=sc,
                latency_ms=elapsed_ms,
            )
        )
        return sc
