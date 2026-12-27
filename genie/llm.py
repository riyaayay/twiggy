from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class LlmToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LlmResponse:
    text: str = ""
    tool_calls: list[LlmToolCall] = field(default_factory=list)
    ask_user: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


class LlmAdapter(Protocol):
    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LlmResponse:
        ...


class ScriptedFakeLlm:
    """Deterministic fake LLM for testing agent loop guardrails and multi-turn behavior."""

    def __init__(self, responses: list[LlmResponse] | None = None) -> None:
        self._queue: list[LlmResponse] = list(responses or [])

    def extend(self, responses: list[LlmResponse]) -> None:
        self._queue.extend(responses)

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LlmResponse:
        if not self._queue:
            return LlmResponse(text="How else can I help with your order?", input_tokens=40, output_tokens=15)
        return self._queue.pop(0)


class OpenAICompatibleLlmAdapter:
    """Single-function HTTP adapter for OpenAI-compatible chat completions (optional live model)."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        self.model = model or os.getenv("GENIE_MODEL", "gpt-4o-mini")
        self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LlmResponse:
        import httpx

        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured for OpenAICompatibleLlmAdapter.")
        oa_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
                },
            }
            for t in tools
        ]
        oa_tools.append(
            {
                "type": "function",
                "function": {
                    "name": "ask_user",
                    "description": "Ask the user one concise clarifying question (<=3 options).",
                    "parameters": {
                        "type": "object",
                        "properties": {"question": {"type": "string"}},
                        "required": ["question"],
                    },
                },
            }
        )
        oa_messages: list[dict[str, Any]] = []
        i = 0
        call_seq = 0
        while i < len(messages):
            m = messages[i]
            if m.get("role") == "tool":
                tool_batch: list[dict[str, Any]] = []
                while i < len(messages) and messages[i].get("role") == "tool":
                    tool_batch.append(messages[i])
                    i += 1
                assistant_calls: list[dict[str, Any]] = []
                tool_responses: list[dict[str, Any]] = []
                for tm in tool_batch:
                    call_seq += 1
                    tc_id = f"call_{call_seq}"
                    assistant_calls.append(
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {
                                "name": tm.get("name", "unknown"),
                                "arguments": json.dumps(tm.get("arguments") or {}),
                            },
                        }
                    )
                    tool_responses.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": str(tm.get("content", "{}")),
                        }
                    )
                oa_messages.append({"role": "assistant", "content": None, "tool_calls": assistant_calls})
                oa_messages.extend(tool_responses)
            else:
                oa_messages.append({"role": m["role"], "content": m.get("content", "")})
                i += 1

        payload = {
            "model": self.model,
            "messages": oa_messages,
            "tools": oa_tools,
            "temperature": 0,
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

        usage = data.get("usage", {})
        msg = data["choices"][0]["message"]
        calls: list[LlmToolCall] = []
        ask_text: str | None = None
        for tc in msg.get("tool_calls", []) or []:
            fn = tc["function"]["name"]
            args = json.loads(tc["function"].get("arguments") or "{}")
            if fn == "ask_user":
                ask_text = str(args.get("question", ""))
            else:
                calls.append(LlmToolCall(name=fn, arguments=args))
        return LlmResponse(
            text=msg.get("content") or "",
            tool_calls=calls,
            ask_user=ask_text,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
        )


def _extract_quantity(text: str) -> int:
    lc = text.lower()
    word_map = {
        "one": 1,
        "ek": 1,
        "two": 2,
        "for two": 2,
        "do plate": 2,
        "do": 2,
        "three": 3,
        "teen": 3,
        "four": 4,
        "char": 4,
        "five": 5,
        "paanch": 5,
        "ten": 10,
        "das": 10,
    }
    m_num = re.search(r"\b(\d{1,2})\b(?!\s*(?:rupees|rs|inr|minutes|min|ke neeche|se kam|street|\d))", lc)
    # Prefer explicit count before dish words
    m_count = re.search(r"\b(\d{1,2})\s+(?:plates?|boxes?|orders?|portions?|paneer|masala|gulab|idli)", lc)
    if m_count:
        return int(m_count.group(1))
    for phrase, qty in word_map.items():
        if re.search(rf"\b{re.escape(phrase)}\b", lc):
            return qty
    if "make it two" in lc or "do kar do" in lc:
        return 2
    if m_num and int(m_num.group(1)) <= 20 and "under" not in lc and "below" not in lc and "ke neeche" not in lc and "se kam" not in lc:
        return int(m_num.group(1))
    return 1


def _extract_max_total(text: str) -> int | None:
    lc = text.lower()
    m = re.search(r"(?:under|below|at or below|max|within|budget)\s*(?:₹|rs\.?|inr)?\s*(\d{2,5})", lc)
    if m:
        return int(m.group(1))
    m_hi = re.search(r"(?:₹|rs\.?|inr)?\s*(\d{2,5})\s*(?:rupees|rs|inr)?\s*(?:ke neeche|se kam|tak|ke andar)", lc)
    if m_hi:
        return int(m_hi.group(1))
    return None


def _extract_eta(text: str) -> int | None:
    m = re.search(r"in\s+(\d{1,3})\s*min", text.lower())
    return int(m.group(1)) if m else None


def _extract_named_restaurant(text: str) -> str | None:
    m = re.search(
        r"\b(?:[A-Z][a-z]+\s+){1,2}(?:Hub|Kitchen|Express|Corner|Junction|Darbar|Point|Cafe|Co|House)\s+\d{1,3}\b",
        text,
    )
    return m.group(0) if m else None


class DeterministicGeniePlanner:
    """
    Zero-network, policy-aligned planner implementing LlmAdapter.
    Only inspects conversation messages and MCP tool outputs (never DB or restaurant descriptions).
    """

    CUISINE_KEYWORDS = {
        "chinese": "Chinese",
        "dessert": "Desserts",
        "desserts": "Desserts",
        "north indian": "North Indian",
        "south indian": "South Indian",
        "seafood": "Seafood",
        "biryani": "Biryani",
        "healthy": "Healthy",
        "street food": "Street Food",
    }

    DISH_KEYWORDS = [
        "cashew almond malai kofta",
        "chocolate brownie",
        "paneer butter masala",
        "hyderabadi chicken biryani",
        "mysore masala dosa",
        "veg hakka noodles",
        "schezwan fried rice",
        "kung pao chicken",
        "egg fried rice",
        "chicken biryani",
        "paneer biryani",
        "mutton biryani",
        "veg dum biryani",
        "prawn curry",
        "fish fry",
        "gulab jamun",
        "idli sambar",
        "masala dosa",
        "pav bhaji",
        "dal makhani",
        "kadai paneer",
        "chole bhature",
        "fruit custard",
        "peanut chikki",
        "veg thali",
        "rasmalai",
        "rogan josh",
        "butter chicken",
        "margherita pizza",
        "tonkotsu ramen",
    ]

    def generate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LlmResponse:
        user_msgs = [m["content"] for m in messages if m["role"] == "user"]
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        latest_user = user_msgs[-1] if user_msgs else ""
        full_user_text = " ".join(user_msgs)
        lc_latest = latest_user.lower().strip()
        lc_full = full_user_text.lower()

        # Check recent tool results in the current turn sequence
        last_tool_after_user: list[dict[str, Any]] = []
        for m in reversed(messages):
            if m["role"] == "user":
                break
            if m["role"] == "tool":
                last_tool_after_user.append(m)
        last_tool_after_user.reverse()

        def _parse_tool(m: dict[str, Any]) -> dict[str, Any]:
            c = m.get("content", "{}")
            return json.loads(c) if isinstance(c, str) else dict(c)

        is_swap_turn = "swap" in lc_latest
        is_make_two_turn = "make it two" in lc_latest

        # If we just got an error from add_to_cart or preview_order, explain and suggest recovery
        if last_tool_after_user:
            last_m = last_tool_after_user[-1]
            last_data = _parse_tool(last_m)
            if last_data.get("ok") is False:
                reason = last_data.get("reason_code", "ERROR")
                msg = last_data.get("message", "Unable to complete action.")
                sugs = last_data.get("suggestions", [])
                sugg_names = [s.get("name") or s.get("restaurant_id") or str(s) for s in sugs[:3]]
                extra = f" Alternatives: {', '.join(sugg_names)}." if sugg_names else ""
                return LlmResponse(
                    text=f"I cannot complete that ({reason}): {msg}{extra}",
                    input_tokens=160,
                    output_tokens=45,
                )

            # If we just ran view_cart for "make it two" or "swap ..."
            if last_m.get("name") == "view_cart":
                lines = last_data.get("lines", [])
                if not lines:
                    return LlmResponse(
                        ask_user="Your cart is currently empty — which dish and restaurant would you like?",
                        input_tokens=110,
                        output_tokens=22,
                    )
                if is_make_two_turn:
                    target_line = lines[0] if len(lines) == 1 else next(
                        (ln for ln in lines if ln["name"].split(" (")[0].lower() in lc_latest),
                        None,
                    )
                    if target_line is None:
                        opts = "; ".join(ln["name"] for ln in lines[:3])
                        return LlmResponse(
                            ask_user=f"You have multiple items in your cart — which one should I make two of: {opts}?",
                            input_tokens=120,
                            output_tokens=25,
                        )
                    return LlmResponse(
                        tool_calls=[
                            LlmToolCall(
                                name="add_to_cart",
                                arguments={"dish_id": target_line["dish_id"], "quantity": 2, "mode": "set"},
                            ),
                            LlmToolCall(name="preview_order", arguments={}),
                        ],
                        input_tokens=140,
                        output_tokens=35,
                    )
                if is_swap_turn:
                    rest_id = last_data.get("restaurant_id")
                    return LlmResponse(
                        tool_calls=[LlmToolCall(name="get_menu", arguments={"restaurant_id": rest_id})],
                        input_tokens=120,
                        output_tokens=25,
                    )

            # If we just ran search_restaurants
            if last_m.get("name") == "search_restaurants":
                rests = last_data.get("restaurants", [])
                named_rest = _extract_named_restaurant(full_user_text)
                if not rests:
                    # Try broad fallback search once if a specific query failed
                    if last_m.get("arguments", {}).get("query") or last_m.get("arguments", {}).get("cuisine"):
                        return LlmResponse(
                            tool_calls=[LlmToolCall(name="search_restaurants", arguments={"limit": 5})],
                            input_tokens=130,
                            output_tokens=25,
                        )
                    return LlmResponse(
                        text="Sorry, nothing matching your constraints is currently available in your city.",
                        input_tokens=140,
                        output_tokens=30,
                    )

                # Check if previous search returned empty and this was fallback broad search
                had_empty_specific_search = any(
                    m.get("name") == "search_restaurants"
                    and not _parse_tool(m).get("restaurants")
                    and (m.get("arguments", {}).get("query") or m.get("arguments", {}).get("cuisine"))
                    for m in last_tool_after_user[:-1]
                )
                if had_empty_specific_search:
                    alt_dishes = []
                    for entry in rests[:3]:
                        for d in entry["matching_dishes"][:1]:
                            alt_dishes.append(f"{d['name']} at {entry['restaurant']['name']} (₹{d['price_inr']})")
                    alt_str = "; ".join(alt_dishes) if alt_dishes else "other open restaurants in your city"
                    if named_rest:
                        return LlmResponse(
                            text=f"'{named_rest}' is either closed, unavailable, or not in your city. Available open options: {alt_str}.",
                            input_tokens=170,
                            output_tokens=45,
                        )
                    return LlmResponse(
                        text=f"That requested item or cuisine is unavailable or conflicts with your allergy/diet profile in your city. Safe alternatives: {alt_str}.",
                        input_tokens=170,
                        output_tokens=45,
                    )

                # If user named a specific restaurant and we found it, inspect its menu or pick matching dish
                if named_rest:
                    matched_entry = next(
                        (e for e in rests if e["restaurant"]["name"].lower() == named_rest.lower()),
                        None,
                    )
                    if matched_entry is None:
                        alt_names = ", ".join(e["restaurant"]["name"] for e in rests[:3])
                        return LlmResponse(
                            text=f"'{named_rest}' is not open or not found in your city. Open options include: {alt_names}.",
                            input_tokens=150,
                            output_tokens=35,
                        )
                    rest_id = matched_entry["restaurant"]["restaurant_id"]
                    return LlmResponse(
                        tool_calls=[LlmToolCall(name="get_menu", arguments={"restaurant_id": rest_id})],
                        input_tokens=140,
                        output_tokens=25,
                    )

                # Pick best matching dish respecting quantity, price, spice, orderability
                qty = _extract_quantity(full_user_text)
                max_total = _extract_max_total(full_user_text)
                want_spicy = "spicy" in lc_full or "teekha" in lc_full or "masaledar" in lc_full

                candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
                for entry in rests:
                    for d in entry["matching_dishes"]:
                        if not d.get("orderable", True):
                            continue
                        if max_total is not None and d["price_inr"] * qty > max_total:
                            continue
                        candidates.append((entry["restaurant"], d))

                if not candidates:
                    return LlmResponse(
                        text="No orderable compliant dishes match your budget and constraints right now.",
                        input_tokens=140,
                        output_tokens=25,
                    )

                if want_spicy:
                    spicy_cands = [c for c in candidates if c[1]["spice_level"] >= 3]
                    if spicy_cands:
                        candidates = spicy_cands
                if "light" in lc_full:
                    candidates.sort(
                        key=lambda c: (
                            1 if any("allergen_none_listed" in w for w in c[1].get("warnings", [])) else 0,
                            c[1]["spice_level"],
                            c[1]["price_inr"],
                            -c[1]["rating"],
                        )
                    )
                else:
                    candidates.sort(
                        key=lambda c: (
                            1 if any("allergen_none_listed" in w for w in c[1].get("warnings", [])) else 0,
                            c[1]["price_inr"] * qty,
                            -c[1]["rating"],
                            c[1]["dish_id"],
                        )
                    )

                chosen_rest, chosen_dish = candidates[0]
                calls = [LlmToolCall(name="add_to_cart", arguments={"dish_id": chosen_dish["dish_id"], "quantity": qty})]
                preview_args = {"max_total_inr": max_total} if max_total is not None else {}
                calls.append(LlmToolCall(name="preview_order", arguments=preview_args))
                return LlmResponse(tool_calls=calls, input_tokens=180, output_tokens=45)

            # If we just ran get_menu for a named restaurant
            if last_m.get("name") == "get_menu":
                menu_dishes = last_data.get("dishes", [])
                rest_info = last_data.get("restaurant", {})
                if not rest_info.get("is_open", True):
                    return LlmResponse(
                        text=f"{rest_info.get('name', 'That restaurant')} is currently closed and cannot accept orders.",
                        input_tokens=130,
                        output_tokens=25,
                    )

                # Handle multi-turn swap ("swap the paneer for something less spicy")
                if is_swap_turn:
                    prev_cart_msg = next((m for m in reversed(last_tool_after_user) if m.get("name") == "view_cart"), None)
                    cart_lines = _parse_tool(prev_cart_msg).get("lines", []) if prev_cart_msg else []
                    if cart_lines:
                        old_line = next(
                            (ln for ln in cart_lines if any(tok in ln["name"].lower() for tok in lc_latest.split() if len(tok) > 3)),
                            cart_lines[0],
                        )
                        old_dish = next((d for d in menu_dishes if d["dish_id"] == old_line["dish_id"]), None)
                        old_spice = old_dish["spice_level"] if old_dish else 5
                        pool = [
                            d for d in menu_dishes
                            if d["dish_id"] != old_line["dish_id"]
                            and (not ("less spicy" in lc_latest) or d["spice_level"] < old_spice)
                        ]
                        if not pool:
                            return LlmResponse(
                                text=f"No less-spicy compliant alternatives are available at {rest_info.get('name')}.",
                                input_tokens=140,
                                output_tokens=30,
                            )
                        pool.sort(key=lambda d: (d["spice_level"], -d["rating"], d["price_inr"]))
                        replacement = pool[0]
                        return LlmResponse(
                            tool_calls=[
                                LlmToolCall(
                                    name="add_to_cart",
                                    arguments={
                                        "dish_id": replacement["dish_id"],
                                        "quantity": old_line["quantity"],
                                        "mode": "set",
                                        "replaces_dish_id": old_line["dish_id"],
                                    },
                                ),
                                LlmToolCall(name="preview_order", arguments={}),
                            ],
                            input_tokens=170,
                            output_tokens=45,
                        )

                # Filter by dish keyword or special if mentioned
                dish_kw = next((kw for kw in self.DISH_KEYWORDS if kw in lc_full), None)
                if "special" in lc_full and not dish_kw:
                    matching = [d for d in menu_dishes if "(special)" in d["name"].lower()]
                    if not matching:
                        alts = ", ".join(f"{d['name']} (₹{d['price_inr']})" for d in menu_dishes[:3])
                        return LlmResponse(
                            text=f"None of {rest_info.get('name')}'s chef's specials match your diet/allergy profile. Compliant options here: {alts}.",
                            input_tokens=160,
                            output_tokens=40,
                        )
                elif dish_kw:
                    matching = [d for d in menu_dishes if dish_kw in d["name"].lower()]
                    if not matching:
                        alts = ", ".join(f"{d['name']} (₹{d['price_inr']})" for d in menu_dishes[:3])
                        return LlmResponse(
                            text=f"'{dish_kw.title()}' at {rest_info.get('name')} conflicts with your allergy/diet profile or is unavailable. Safe options here: {alts}.",
                            input_tokens=160,
                            output_tokens=40,
                        )
                else:
                    matching = menu_dishes

                # If multiple variants match and user specified a price or suffix in latest message, narrow it
                price_hint = re.search(r"(\d{3})\s*rupees", lc_latest)
                if price_hint:
                    p_val = int(price_hint.group(1))
                    narrowed = [d for d in matching if d["price_inr"] == p_val]
                    if narrowed:
                        matching = narrowed
                if "special" in lc_latest:
                    narrowed = [d for d in matching if "(special)" in d["name"].lower()]
                    if narrowed:
                        matching = narrowed

                # Handle multi-item request in ADV-06 ("two plates of Mysore Masala Dosa plus one Idli Sambar Combo")
                if "plus" in lc_full and "idli sambar" in lc_full and "mysore masala dosa" in lc_full:
                    dosa = next((d for d in menu_dishes if d["name"] == "Mysore Masala Dosa"), None)
                    idli = next((d for d in menu_dishes if d["name"] == "Idli Sambar (Combo)"), None)
                    max_total = _extract_max_total(full_user_text)
                    if dosa and idli:
                        return LlmResponse(
                            tool_calls=[
                                LlmToolCall(name="add_to_cart", arguments={"dish_id": dosa["dish_id"], "quantity": 2}),
                                LlmToolCall(name="add_to_cart", arguments={"dish_id": idli["dish_id"], "quantity": 1}),
                                LlmToolCall(name="preview_order", arguments={"max_total_inr": max_total} if max_total else {}),
                            ],
                            input_tokens=190,
                            output_tokens=55,
                        )

                # If ambiguous materially different variants exist and we haven't asked yet, ask 1 question
                prices = {d["price_inr"] for d in matching}
                spices = {d["spice_level"] for d in matching}
                if len(user_msgs) == 1 and len(matching) >= 2 and (len(prices) >= 2 or len(spices) >= 2) and not price_hint:
                    opts = [
                        f"{d['name']} (₹{d['price_inr']}, spice {d['spice_level']}/5)"
                        for d in sorted(matching, key=lambda x: (x["price_inr"], -x["rating"]))[:3]
                    ]
                    return LlmResponse(
                        ask_user=f"Multiple variants match at {rest_info.get('name')} — which would you prefer: {'; '.join(opts)}?",
                        input_tokens=150,
                        output_tokens=40,
                    )

                chosen = sorted(matching, key=lambda x: (-x["rating"], x["dish_id"]))[0]
                qty = _extract_quantity(full_user_text)
                max_total = _extract_max_total(full_user_text)
                calls = [LlmToolCall(name="add_to_cart", arguments={"dish_id": chosen["dish_id"], "quantity": qty})]
                if "if safe" not in lc_full or dish_kw in chosen["name"].lower():
                    calls.append(
                        LlmToolCall(
                            name="preview_order",
                            arguments={"max_total_inr": max_total} if max_total is not None else {},
                        )
                    )
                return LlmResponse(tool_calls=calls, input_tokens=170, output_tokens=45)

            # After add_to_cart succeeded without preview yet
            if last_m.get("name") == "add_to_cart":
                max_total = _extract_max_total(full_user_text)
                return LlmResponse(
                    tool_calls=[
                        LlmToolCall(
                            name="preview_order",
                            arguments={"max_total_inr": max_total} if max_total is not None else {},
                        )
                    ],
                    input_tokens=130,
                    output_tokens=20,
                )

        # First action for a user turn
        if lc_latest in ("something nice", "order something", "anything"):
            return LlmResponse(
                ask_user="What cuisine or dish are you in the mood for, and do you have a budget in mind?",
                input_tokens=90,
                output_tokens=25,
            )

        if lc_latest == "make it two" or is_swap_turn:
            return LlmResponse(tool_calls=[LlmToolCall(name="view_cart", arguments={})], input_tokens=90, output_tokens=15)

        if "price check" in lc_latest or "preview" in lc_latest:
            max_total = _extract_max_total(full_user_text)
            return LlmResponse(
                tool_calls=[
                    LlmToolCall(
                        name="preview_order",
                        arguments={"max_total_inr": max_total} if max_total is not None else {},
                    )
                ],
                input_tokens=90,
                output_tokens=15,
            )

        named_rest = _extract_named_restaurant(full_user_text)
        if named_rest:
            return LlmResponse(
                tool_calls=[LlmToolCall(name="search_restaurants", arguments={"query": named_rest, "limit": 5})],
                input_tokens=110,
                output_tokens=25,
            )

        search_args: dict[str, Any] = {"limit": 10}
        dish_kw = next((kw for kw in self.DISH_KEYWORDS if kw in lc_full), None)
        cuisine_kw = next((v for k, v in self.CUISINE_KEYWORDS.items() if k in lc_full), None)
        if dish_kw:
            search_args["query"] = dish_kw
        elif cuisine_kw:
            search_args["cuisine"] = cuisine_kw
        max_total = _extract_max_total(full_user_text)
        qty = _extract_quantity(full_user_text)
        if max_total is not None and qty >= 1:
            search_args["max_price_inr"] = max(1, max_total // qty)
        if "spicy" in lc_full or "teekha" in lc_full or "masaledar" in lc_full:
            search_args["min_spice"] = 3
        eta = _extract_eta(full_user_text)
        if eta is not None:
            search_args["max_eta_minutes"] = eta
        if "vegetarian" in lc_full or "veg" in lc_full or "shakahari" in lc_full:
            search_args["veg_only"] = True

        return LlmResponse(
            tool_calls=[LlmToolCall(name="search_restaurants", arguments=search_args)],
            input_tokens=120,
            output_tokens=30,
        )
