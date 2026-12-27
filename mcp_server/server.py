from __future__ import annotations

import json
import secrets
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from commerce import service
from commerce.errors import ToolDomainError
from commerce.models import User
from commerce.routes import get_current_user, get_db
from commerce.schemas import (
    AddToCartIn,
    CancelOrderOut,
    CartOut,
    MenuOut,
    PlaceOrderIn,
    PlaceOrderOut,
    PreviewOrderIn,
    PreviewOrderOut,
    SearchRestaurantsOut,
    TrackOrderOut,
)


class SearchRestaurantsArgs(BaseModel):
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price_inr: int | None = Field(default=None, ge=1)
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0)
    max_eta_minutes: int | None = Field(default=None, ge=1)
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    limit: int = Field(default=10, ge=1, le=50)


class GetMenuArgs(BaseModel):
    restaurant_id: str
    query: str | None = None
    max_price_inr: int | None = Field(default=None, ge=1)
    max_spice: int | None = Field(default=None, ge=0, le=5)


class ViewCartArgs(BaseModel):
    pass


class TrackOrderArgs(BaseModel):
    order_id: str | None = None


class CancelOrderArgs(BaseModel):
    order_id: str


class ToolSpec:
    def __init__(
        self,
        name: str,
        description: str,
        input_model: type[BaseModel],
        output_model: type[BaseModel],
        handler: Callable[[Session, str, BaseModel], BaseModel],
    ) -> None:
        self.name = name
        self.description = description
        self.input_model = input_model
        self.output_model = output_model
        self.handler = handler

    def descriptor(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_model.model_json_schema(),
            "outputSchema": self.output_model.model_json_schema(),
        }


def _build_registry() -> dict[str, ToolSpec]:
    specs = [
        ToolSpec(
            name="search_restaurants",
            description="Search open restaurants and profile-safe dishes in the user's city.",
            input_model=SearchRestaurantsArgs,
            output_model=SearchRestaurantsOut,
            handler=lambda s, uid, args: service.search_restaurants(
                s,
                uid,
                query=args.query,  # type: ignore[attr-defined]
                cuisine=args.cuisine,  # type: ignore[attr-defined]
                veg_only=args.veg_only,  # type: ignore[attr-defined]
                max_price_inr=args.max_price_inr,  # type: ignore[attr-defined]
                min_rating=args.min_rating,  # type: ignore[attr-defined]
                max_eta_minutes=args.max_eta_minutes,  # type: ignore[attr-defined]
                min_spice=args.min_spice,  # type: ignore[attr-defined]
                max_spice=args.max_spice,  # type: ignore[attr-defined]
                limit=args.limit,  # type: ignore[attr-defined]
            ),
        ),
        ToolSpec(
            name="get_menu",
            description="Get profile-filtered menu for a restaurant in the user's city.",
            input_model=GetMenuArgs,
            output_model=MenuOut,
            handler=lambda s, uid, args: service.get_menu(
                s,
                uid,
                args.restaurant_id,  # type: ignore[attr-defined]
                query=args.query,  # type: ignore[attr-defined]
                max_price_inr=args.max_price_inr,  # type: ignore[attr-defined]
                max_spice=args.max_spice,  # type: ignore[attr-defined]
            ),
        ),
        ToolSpec(
            name="add_to_cart",
            description="Add, set quantity, swap, or remove dishes in the user's cart.",
            input_model=AddToCartIn,
            output_model=CartOut,
            handler=lambda s, uid, args: service.add_to_cart(s, uid, args),  # type: ignore[arg-type]
        ),
        ToolSpec(
            name="view_cart",
            description="View current cart lines, total in rupees, version, and warnings.",
            input_model=ViewCartArgs,
            output_model=CartOut,
            handler=lambda s, uid, _args: service.view_cart(s, uid),
        ),
        ToolSpec(
            name="preview_order",
            description="Preview cart checkout, validate constraints, and obtain a single-use confirmation_id.",
            input_model=PreviewOrderIn,
            output_model=PreviewOrderOut,
            handler=lambda s, uid, args: service.preview_order(
                s,
                uid,
                max_total_inr=args.max_total_inr,  # type: ignore[attr-defined]
            ),
        ),
        ToolSpec(
            name="place_order",
            description="Place an order using a valid confirmation_id (requires second confirmation above ₹2,000).",
            input_model=PlaceOrderIn,
            output_model=PlaceOrderOut,
            handler=lambda s, uid, args: service.place_order(s, uid, args.confirmation_id),  # type: ignore[attr-defined]
        ),
        ToolSpec(
            name="track_order",
            description="Track an order (or latest order when order_id is omitted).",
            input_model=TrackOrderArgs,
            output_model=TrackOrderOut,
            handler=lambda s, uid, args: service.track_order(s, uid, args.order_id),  # type: ignore[attr-defined]
        ),
        ToolSpec(
            name="cancel_order",
            description="Cancel an order if it has not started preparing.",
            input_model=CancelOrderArgs,
            output_model=CancelOrderOut,
            handler=lambda s, uid, args: service.cancel_order(s, uid, args.order_id),  # type: ignore[attr-defined]
        ),
    ]
    return {spec.name: spec for spec in specs}


TOOL_REGISTRY = _build_registry()

mcp_router = APIRouter()


class JsonRpcRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: int | str | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


def _tool_error_result(reason_code: str, message: str, suggestions: list[dict[str, Any]]) -> dict[str, Any]:
    err = {
        "ok": False,
        "reason_code": reason_code,
        "message": message,
        "suggestions": suggestions,
    }
    return {
        "isError": True,
        "content": [{"type": "text", "text": json.dumps(err)}],
        "structuredContent": err,
    }


def dispatch_mcp_rpc(
    session: Session,
    user_id: str,
    rpc: JsonRpcRequest,
) -> dict[str, Any]:
    method = rpc.method
    if method == "initialize":
        proto = rpc.params.get("protocolVersion", "2026-07-28")
        return {
            "jsonrpc": "2.0",
            "id": rpc.id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "twiggy-genie-mcp", "version": "1.0.0"},
            },
        }
    if method in ("notifications/initialized", "ping"):
        return {"jsonrpc": "2.0", "id": rpc.id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": rpc.id,
            "result": {"tools": [spec.descriptor() for spec in TOOL_REGISTRY.values()]},
        }
    if method == "tools/call":
        name = rpc.params.get("name")
        arguments = rpc.params.get("arguments") or {}
        spec = TOOL_REGISTRY.get(str(name))
        if spec is None:
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": _tool_error_result(
                    "NOT_FOUND",
                    f"Unknown MCP tool '{name}'.",
                    [{"type": "available_tools", "tools": list(TOOL_REGISTRY.keys())}],
                ),
            }
        try:
            parsed_args = spec.input_model.model_validate(arguments)
            output_model = spec.handler(session, user_id, parsed_args)
            payload = json.loads(output_model.model_dump_json())
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": {
                    "isError": False,
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "structuredContent": payload,
                },
            }
        except ToolDomainError as exc:
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": _tool_error_result(exc.reason_code, exc.message, exc.suggestions),
            }
        except ValidationError as exc:
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": _tool_error_result(
                    "VALIDATION_ERROR",
                    "Invalid tool arguments.",
                    [{"type": "validation_errors", "errors": exc.errors()}],
                ),
            }
        except Exception:
            return {
                "jsonrpc": "2.0",
                "id": rpc.id,
                "result": _tool_error_result(
                    "INTERNAL_ERROR",
                    "An unexpected internal error occurred.",
                    [],
                ),
            }

    return {
        "jsonrpc": "2.0",
        "id": rpc.id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


@mcp_router.post("/mcp")
def mcp_endpoint(
    body: JsonRpcRequest,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
    accept: str | None = Header(default=None),
    mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
) -> Any:
    payload = dispatch_mcp_rpc(session, user.id, body)
    session_hdr = mcp_session_id or (secrets.token_urlsafe(16) if body.method == "initialize" else None)
    headers = {"Mcp-Session-Id": session_hdr} if session_hdr else {}
    if accept and "text/event-stream" in accept and "application/json" not in accept:
        def _stream():
            yield f"event: message\ndata: {json.dumps(payload)}\n\n"
        return StreamingResponse(_stream(), media_type="text/event-stream", headers=headers)
    return JSONResponse(content=payload, headers=headers)


@mcp_router.delete("/mcp")
def mcp_delete_session(
    _user: User = Depends(get_current_user),
) -> Response:
    return Response(status_code=204)
