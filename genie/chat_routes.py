from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from commerce import service
from commerce.errors import ToolDomainError
from commerce.models import ChatSession, User
from commerce.routes import get_current_user, get_db
from genie.llm import DeterministicGeniePlanner, LlmAdapter, LlmResponse, OpenAICompatibleLlmAdapter
from genie.loop import GenieAgent
from mcp_server.client import McpClient

logger = logging.getLogger(__name__)


class _FallbackChatLlm:
    """Use OpenAI-compatible LLM when available, falling back to deterministic planner on API/quota errors."""

    def __init__(self, primary: LlmAdapter, fallback: LlmAdapter) -> None:
        self.primary = primary
        self.fallback = fallback
        self._degraded = False

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LlmResponse:
        if self._degraded:
            return self.fallback.generate(messages, tools)
        try:
            return self.primary.generate(messages, tools)
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
            logger.warning("Primary LLM failed (%s); falling back to DeterministicGeniePlanner.", exc)
            self._degraded = True
            return self.fallback.generate(messages, tools)


def _default_llm() -> LlmAdapter:
    if os.getenv("OPENAI_API_KEY", "").strip():
        return _FallbackChatLlm(OpenAICompatibleLlmAdapter(), DeterministicGeniePlanner())
    return DeterministicGeniePlanner()

chat_router = APIRouter()
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


class ChatStreamIn(BaseModel):
    message: str
    session_id: str | None = None


class ChatConfirmIn(BaseModel):
    session_id: str
    confirmation_id: str


class _SSEStreamingResponse(StreamingResponse):
    def __init__(self, gen_fn, media_type: str = "text/event-stream") -> None:
        self.sync_generator = gen_fn
        super().__init__(gen_fn(), media_type=media_type)


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _session_factory_from(session: Session) -> sessionmaker[Session]:
    return sessionmaker(bind=session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False)


def _extract_bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


@chat_router.get("/", response_class=HTMLResponse)
def chat_ui_home() -> HTMLResponse:
    if STATIC_INDEX.exists():
        return HTMLResponse(content=STATIC_INDEX.read_text(encoding="utf-8"))
    alt = Path.cwd() / "genie" / "static" / "index.html"
    if alt.exists():
        return HTMLResponse(content=alt.read_text(encoding="utf-8"))
    raise ToolDomainError("INTERNAL_ERROR", f"UI template missing at {STATIC_INDEX}", status_code=500)


@chat_router.post("/chat/stream")
def chat_stream(
    body: ChatStreamIn,
    authorization: str | None = Header(default=None),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    sf = _session_factory_from(session)
    token = _extract_bearer(authorization)
    mcp = McpClient(session_factory=sf, user_id=user.id, bearer_token=token)
    agent = GenieAgent(
        session_factory=sf,
        user_id=user.id,
        mcp_client=mcp,
        llm=_default_llm(),
        chat_session_id=body.session_id,
    )
    turn = agent.handle_turn(body.message)
    with sf() as s2:
        cart_out = service.view_cart(s2, user.id)
    cart_json = json.loads(cart_out.model_dump_json())

    def _gen():
        for ev in turn.events:
            ev_type = ev.get("type", "tool_call")
            yield _sse(ev_type, ev)
        yield _sse("cart_update", cart_json)
        yield _sse("message", {"text": turn.reply})
        yield _sse(
            "done",
            {
                "session_id": agent.chat_session_id,
                "asked_question": turn.asked_question,
                "pending_confirmation": turn.pending_confirmation,
                "order_id": turn.order_id,
                "order_status": turn.order_status,
            },
        )

    return _SSEStreamingResponse(_gen, media_type="text/event-stream")


@chat_router.post("/chat/confirm")
def chat_confirm(
    body: ChatConfirmIn,
    authorization: str | None = Header(default=None),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    cs = session.scalar(
        select(ChatSession).where(ChatSession.id == body.session_id, ChatSession.user_id == user.id)
    )
    if cs is None or cs.pending_confirmation != body.confirmation_id:
        raise ToolDomainError(
            "CONFIRMATION_INVALID",
            "No matching pending confirmation for this chat session.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=400,
        )

    sf = _session_factory_from(session)
    token = _extract_bearer(authorization)
    mcp = McpClient(session_factory=sf, user_id=user.id, bearer_token=token)
    agent = GenieAgent(
        session_factory=sf,
        user_id=user.id,
        mcp_client=mcp,
        llm=_default_llm(),
        chat_session_id=body.session_id,
    )
    turn = agent.handle_turn("yes")
    with sf() as s2:
        cart_out = service.view_cart(s2, user.id)
    cart_json = json.loads(cart_out.model_dump_json())

    def _gen():
        for ev in turn.events:
            yield _sse(ev.get("type", "tool_call"), ev)
        yield _sse("cart_update", cart_json)
        yield _sse("message", {"text": turn.reply})
        yield _sse(
            "done",
            {
                "session_id": agent.chat_session_id,
                "pending_confirmation": turn.pending_confirmation,
                "order_id": turn.order_id,
                "order_status": turn.order_status,
            },
        )

    return _SSEStreamingResponse(_gen, media_type="text/event-stream")


@chat_router.get("/chat/orders/{order_id}/events")
def chat_order_events(
    order_id: str,
    once: bool = Query(default=False),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> StreamingResponse:
    sf = _session_factory_from(session)
    initial = service.track_order(session, user.id, order_id=order_id)
    initial_json = json.loads(initial.model_dump_json())

    def _gen():
        yield _sse("order_update", initial_json)
        if once or initial_json["status"] in ("DELIVERED", "CANCELLED"):
            return
        last_status = initial_json["status"]
        for _ in range(30):
            time.sleep(1.0)
            with sf() as s2:
                cur = json.loads(service.track_order(s2, user.id, order_id=order_id).model_dump_json())
            if cur["status"] != last_status:
                last_status = cur["status"]
                yield _sse("order_update", cur)
            if cur["status"] in ("DELIVERED", "CANCELLED"):
                break

    return _SSEStreamingResponse(_gen, media_type="text/event-stream")
