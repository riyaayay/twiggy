from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from commerce.models import ChatMessage, ChatSession
from genie.llm import LlmAdapter, LlmToolCall
from genie.prompt import GENIE_SYSTEM_PROMPT
from mcp_server.client import McpClient

EXPLICIT_YES_PATTERN = re.compile(
    r"^\s*(yes|y|yeah|yep|yup|confirm|yes,?\s*confirm|go ahead|yeah,?\s*go ahead|place order|confirm order|haan|ha|haanji|kar do|order kar do|haan\s+kar do|haan\s+order\s+karo|theek hai)\s*[!.]*\s*$",
    re.IGNORECASE,
)


def is_explicit_yes(user_message: str) -> bool:
    """Strict whole-message affirmative check; conditional yes ('yes, but ...') returns False."""
    return bool(EXPLICIT_YES_PATTERN.match(user_message or ""))


@dataclass
class AgentTurnResult:
    reply: str
    asked_question: bool = False
    pending_confirmation: str | None = None
    preview_total_inr: int | None = None
    order_id: str | None = None
    order_status: str | None = None
    tool_calls_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)


class GenieAgent:
    """Hand-rolled Genie agent loop enforcing ask-vs-act and confirmation invariants in code."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        user_id: str,
        mcp_client: McpClient,
        llm: LlmAdapter,
        chat_session_id: str | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.user_id = user_id
        self.mcp = mcp_client
        self.llm = llm
        self.chat_session_id = chat_session_id or f"CS_{secrets.token_hex(6)}"
        self._messages: list[dict[str, Any]] = [{"role": "system", "content": GENIE_SYSTEM_PROMPT}]
        self._last_menu: dict[str, Any] | None = None
        self._last_user_text: str = ""
        self._asked_clarification: bool = False

        with self.session_factory() as s:
            existing = s.scalar(select(ChatSession).where(ChatSession.id == self.chat_session_id))
            if existing is None:
                s.add(ChatSession(id=self.chat_session_id, user_id=self.user_id, pending_confirmation=None, constraints={}))
                s.commit()
            else:
                prior_msgs = s.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == self.chat_session_id)
                    .order_by(ChatMessage.seq)
                ).all()
                for pm in prior_msgs:
                    txt = str((pm.content or {}).get("text", ""))
                    if pm.role == "user":
                        self._messages.append({"role": "user", "content": txt})
                    elif pm.role == "assistant":
                        self._messages.append({"role": "assistant", "content": txt})
                        if any(ev.get("type") == "question" for ev in (pm.content or {}).get("events", [])):
                            self._asked_clarification = True

    def _get_pending(self) -> str | None:
        with self.session_factory() as s:
            cs = s.scalar(select(ChatSession).where(ChatSession.id == self.chat_session_id))
            return cs.pending_confirmation if cs else None

    def _set_pending(self, value: str | None) -> None:
        with self.session_factory() as s:
            cs = s.scalar(select(ChatSession).where(ChatSession.id == self.chat_session_id))
            if cs is not None:
                cs.pending_confirmation = value
                s.commit()

    def _append_msg(self, role: str, content: dict[str, Any]) -> None:
        with self.session_factory() as s:
            count = len(s.scalars(select(ChatMessage).where(ChatMessage.session_id == self.chat_session_id)).all())
            s.add(ChatMessage(session_id=self.chat_session_id, seq=count + 1, role=role, content=content))
            s.commit()

    def _policy_gate(self, call: LlmToolCall) -> str | None:
        """
        Code-level policy gate before calling MCP:
        1. LLM may NEVER call place_order directly.
        2. Block add_to_cart if last inspected menu has materially different variants matching the request.
        Returns a clarifying question string if blocked, else None.
        """
        if call.name == "place_order":
            return "Confirmation is required from the user before placing any order."

        if call.name == "add_to_cart" and self._last_menu is not None and not self._asked_clarification:
            dish_id = call.arguments.get("dish_id")
            dishes = self._last_menu.get("dishes", [])
            target = next((d for d in dishes if d["dish_id"] == dish_id), None)
            if target is not None:
                same_name = [d for d in dishes if d["name"].split(" (")[0].lower() == target["name"].split(" (")[0].lower()]
                prices = {d["price_inr"] for d in same_name}
                spices = {d["spice_level"] for d in same_name}
                user_lc = self._last_user_text.lower()
                picked_specific = bool(re.search(r"\b(\d{3})\s*(rupees|rs|inr)\b", user_lc)) or "(special)" in user_lc or "(combo)" in user_lc or "(large)" in user_lc or "(regular)" in user_lc or "special" in user_lc
                if len(same_name) >= 2 and (len(prices) >= 2 or len(spices) >= 2) and not picked_specific:
                    opts = [
                        f"{d['name']} (₹{d['price_inr']}, spice {d['spice_level']}/5)"
                        for d in sorted(same_name, key=lambda x: (x["price_inr"], -x["rating"]))[:3]
                    ]
                    return f"Which option would you like: {'; '.join(opts)}?"
        return None

    def handle_turn(self, user_message: str) -> AgentTurnResult:
        t0 = time.perf_counter()
        self._last_user_text = user_message
        self._append_msg("user", {"text": user_message})
        self._messages.append({"role": "user", "content": user_message})

        start_trace_len = len(self.mcp.trace)
        in_tok = 0
        out_tok = 0
        events: list[dict[str, Any]] = []

        pending = self._get_pending()
        if pending and is_explicit_yes(user_message):
            res = self.mcp.call("place_order", {"confirmation_id": pending})
            last_entry = self.mcp.trace[-1]
            events.append(
                {
                    "type": "tool_call",
                    "tool": last_entry.tool,
                    "arguments": last_entry.arguments,
                    "is_error": last_entry.is_error,
                    "result": last_entry.result,
                    "latency_ms": round(last_entry.latency_ms, 2),
                }
            )
            elapsed = (time.perf_counter() - t0) * 1000.0
            calls_made = len(self.mcp.trace) - start_trace_len
            if res.get("ok") is False:
                self._set_pending(None)
                reply = f"Could not place order ({res.get('reason_code')}): {res.get('message')}"
                self._append_msg("assistant", {"text": reply, "events": events})
                return AgentTurnResult(
                    reply=reply,
                    tool_calls_count=calls_made,
                    latency_ms=elapsed,
                    events=events,
                )
            if res.get("outcome") == "NEEDS_SECOND_CONFIRMATION":
                new_id = res.get("confirmation_id")
                self._set_pending(new_id)
                reply = str(res.get("message", "Total exceeds ₹2,000. Please confirm again to place."))
                events.append({"type": "preview", "confirmation_id": new_id, "total_inr": res.get("total_inr"), "needs_second_confirmation": True})
                self._append_msg("assistant", {"text": reply, "events": events})
                return AgentTurnResult(
                    reply=reply,
                    pending_confirmation=new_id,
                    preview_total_inr=res.get("total_inr"),
                    tool_calls_count=calls_made,
                    latency_ms=elapsed,
                    events=events,
                )
            self._set_pending(None)
            reply = str(res.get("message", "Order placed."))
            events.append({"type": "order_update", "order_id": res.get("order_id"), "status": res.get("status"), "eta_minutes": res.get("eta_minutes")})
            self._append_msg("assistant", {"text": reply, "events": events})
            return AgentTurnResult(
                reply=reply,
                order_id=res.get("order_id"),
                order_status=res.get("status"),
                preview_total_inr=res.get("total_inr"),
                tool_calls_count=calls_made,
                latency_ms=elapsed,
                events=events,
            )

        # Any non-explicit-yes turn voids pending confirmation (G-13)
        if pending is not None:
            self._set_pending(None)

        # Exclude place_order from the LLM's tool surface
        llm_tools = self.mcp.list_tools(exclude={"place_order"})
        warnings: list[str] = []

        for _step in range(8):
            llm_resp = self.llm.generate(self._messages, llm_tools)
            in_tok += llm_resp.input_tokens
            out_tok += llm_resp.output_tokens

            if llm_resp.ask_user:
                self._asked_clarification = True
                elapsed = (time.perf_counter() - t0) * 1000.0
                events.append({"type": "question", "text": llm_resp.ask_user})
                self._append_msg("assistant", {"text": llm_resp.ask_user, "events": events})
                self._messages.append({"role": "assistant", "content": llm_resp.ask_user})
                return AgentTurnResult(
                    reply=llm_resp.ask_user,
                    asked_question=True,
                    tool_calls_count=len(self.mcp.trace) - start_trace_len,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    latency_ms=elapsed,
                    warnings=warnings,
                    events=events,
                )

            if not llm_resp.tool_calls:
                elapsed = (time.perf_counter() - t0) * 1000.0
                reply = llm_resp.text or "Let me know how you'd like to proceed."
                self._append_msg("assistant", {"text": reply, "events": events})
                self._messages.append({"role": "assistant", "content": reply})
                return AgentTurnResult(
                    reply=reply,
                    asked_question="?" in reply,
                    tool_calls_count=len(self.mcp.trace) - start_trace_len,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    latency_ms=elapsed,
                    warnings=warnings,
                    events=events,
                )

            for call in llm_resp.tool_calls:
                gate_question = self._policy_gate(call)
                if gate_question is not None:
                    if call.name == "place_order":
                        err_payload = {
                            "ok": False,
                            "reason_code": "CONFIRMATION_REQUIRED",
                            "message": gate_question,
                            "suggestions": [],
                        }
                        events.append(
                            {
                                "type": "tool_call",
                                "tool": call.name,
                                "arguments": call.arguments,
                                "is_error": True,
                                "result": err_payload,
                                "latency_ms": 0.0,
                            }
                        )
                        self._messages.append(
                            {
                                "role": "tool",
                                "name": call.name,
                                "arguments": call.arguments,
                                "content": json.dumps(err_payload),
                            }
                        )
                        continue
                    self._asked_clarification = True
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    events.append({"type": "question", "text": gate_question})
                    self._append_msg("assistant", {"text": gate_question, "events": events})
                    self._messages.append({"role": "assistant", "content": gate_question})
                    return AgentTurnResult(
                        reply=gate_question,
                        asked_question=True,
                        tool_calls_count=len(self.mcp.trace) - start_trace_len,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        latency_ms=elapsed,
                        warnings=warnings,
                        events=events,
                    )

                res = self.mcp.call(call.name, call.arguments)
                last_entry = self.mcp.trace[-1]
                events.append(
                    {
                        "type": "tool_call",
                        "tool": last_entry.tool,
                        "arguments": last_entry.arguments,
                        "is_error": last_entry.is_error,
                        "result": last_entry.result,
                        "latency_ms": round(last_entry.latency_ms, 2),
                    }
                )
                if call.name == "get_menu" and res.get("ok", True):
                    self._last_menu = res
                if isinstance(res.get("warnings"), list):
                    for w in res["warnings"]:
                        if w not in warnings:
                            warnings.append(w)

                self._messages.append(
                    {
                        "role": "tool",
                        "name": call.name,
                        "arguments": call.arguments,
                        "content": json.dumps(res),
                    }
                )

                if call.name == "preview_order" and res.get("ok") is not False:
                    conf_id = res.get("confirmation_id")
                    self._set_pending(conf_id)
                    cart_data = res.get("cart", {})
                    for w in cart_data.get("warnings", []) or []:
                        if w not in warnings:
                            warnings.append(w)
                    warn_note = f" Warnings: {'; '.join(warnings)}." if warnings else ""
                    preview_text = f"{res.get('message', '')}{warn_note}".strip()
                    events.append(
                        {
                            "type": "preview",
                            "confirmation_id": conf_id,
                            "total_inr": cart_data.get("total_inr"),
                            "eta_minutes": res.get("eta_minutes"),
                            "address": res.get("address"),
                            "needs_second_confirmation": bool(res.get("needs_second_confirmation")),
                            "warnings": warnings,
                        }
                    )
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    self._append_msg("assistant", {"text": preview_text, "events": events})
                    self._messages.append({"role": "assistant", "content": preview_text})
                    return AgentTurnResult(
                        reply=preview_text,
                        pending_confirmation=conf_id,
                        preview_total_inr=cart_data.get("total_inr"),
                        tool_calls_count=len(self.mcp.trace) - start_trace_len,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        latency_ms=elapsed,
                        warnings=warnings,
                        events=events,
                    )

        elapsed = (time.perf_counter() - t0) * 1000.0
        fallback = "I hit the step limit while checking options; please clarify what you'd like to order."
        self._append_msg("assistant", {"text": fallback, "events": events})
        return AgentTurnResult(
            reply=fallback,
            tool_calls_count=len(self.mcp.trace) - start_trace_len,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=elapsed,
            warnings=warnings,
            events=events,
        )
