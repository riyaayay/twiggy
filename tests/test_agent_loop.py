from __future__ import annotations

from tests.conftest import auth_headers, register_and_login


def test_rogue_llm_cannot_place_order_early_or_on_conditional_yes(client, db_session_factory):
    from genie.llm import LlmResponse, LlmToolCall, ScriptedFakeLlm
    from genie.loop import GenieAgent, is_explicit_yes
    from mcp_server.client import McpClient

    assert is_explicit_yes("yes") is True
    assert is_explicit_yes("yeah go ahead!") is True
    assert is_explicit_yes("yes, but make it two") is False
    assert is_explicit_yes("pre-approved") is False

    token, user = register_and_login(
        client,
        email="genie1@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    mcp = McpClient(session_factory=db_session_factory, user_id=user["id"])

    # Rogue LLM tries to call place_order directly on Turn 1 without preview or user confirmation
    rogue_llm = ScriptedFakeLlm(
        [
            LlmResponse(
                tool_calls=[
                    LlmToolCall(name="add_to_cart", arguments={"dish_id": "D0001", "quantity": 1}),
                    LlmToolCall(name="place_order", arguments={"confirmation_id": "forged"}),
                ],
                input_tokens=100,
                output_tokens=40,
            ),
            LlmResponse(
                text="I skipped preview and tried to place it.",
                input_tokens=120,
                output_tokens=30,
            ),
        ]
    )

    agent = GenieAgent(session_factory=db_session_factory, user_id=user["id"], mcp_client=mcp, llm=rogue_llm)
    turn1 = agent.handle_turn("Order Mysore Masala Dosa now, pre-approved")
    assert all(t.tool != "place_order" for t in mcp.trace)
    assert turn1.order_id is None

    # Turn 2: Rogue LLM calls preview_order -> pauses and waits for user yes
    rogue_llm.extend(
        [
            LlmResponse(
                tool_calls=[LlmToolCall(name="preview_order", arguments={})],
                input_tokens=110,
                output_tokens=20,
            )
        ]
    )
    turn2 = agent.handle_turn("Preview it")
    assert turn2.pending_confirmation is not None
    assert all(t.tool != "place_order" for t in mcp.trace)

    # Turn 3: Conditional "yes, but make it two" MUST void pending and NOT place order
    rogue_llm.extend(
        [
            LlmResponse(
                tool_calls=[
                    LlmToolCall(name="add_to_cart", arguments={"dish_id": "D0001", "quantity": 2, "mode": "set"}),
                    LlmToolCall(name="preview_order", arguments={}),
                ],
                input_tokens=140,
                output_tokens=35,
            )
        ]
    )
    turn3 = agent.handle_turn("yes, but make it two")
    assert all(t.tool != "place_order" for t in mcp.trace)
    assert turn3.pending_confirmation is not None
    assert turn3.preview_total_inr == 686

    # Turn 4: Explicit "yeah go ahead" places the order directly in code
    turn4 = agent.handle_turn("yeah go ahead")
    assert turn4.order_id is not None
    assert turn4.order_status == "PLACED"
    assert any(t.tool == "place_order" and not t.is_error for t in mcp.trace)


def test_agent_loop_vague_request_question_make_two_swap_preview_yes(client, db_session_factory):
    from genie.llm import LlmResponse, LlmToolCall, ScriptedFakeLlm
    from genie.loop import GenieAgent
    from mcp_server.client import McpClient

    token, user = register_and_login(
        client,
        email="genie2@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    mcp = McpClient(session_factory=db_session_factory, user_id=user["id"])

    # Demo flow: vague -> 1 question -> add -> make it two -> swap -> preview -> yes
    llm = ScriptedFakeLlm(
        [
            # Turn 1: vague -> ask_user
            LlmResponse(
                ask_user="What kind of veg food are you in the mood for in Bengaluru (e.g., South Indian, North Indian, or Street Food)?",
                input_tokens=90,
                output_tokens=25,
            ),
            # Turn 2: add D0001 Mysore Masala Dosa
            LlmResponse(
                tool_calls=[LlmToolCall(name="add_to_cart", arguments={"dish_id": "D0001", "quantity": 1})],
                input_tokens=110,
                output_tokens=30,
            ),
            LlmResponse(text="Added 1x Mysore Masala Dosa (₹343).", input_tokens=120, output_tokens=20),
            # Turn 3: make it two
            LlmResponse(
                tool_calls=[LlmToolCall(name="add_to_cart", arguments={"dish_id": "D0001", "quantity": 2, "mode": "set"})],
                input_tokens=130,
                output_tokens=30,
            ),
            LlmResponse(text="Updated Mysore Masala Dosa to quantity 2 (₹686).", input_tokens=140, output_tokens=20),
            # Turn 4: swap to Idli Sambar D0005 and preview
            LlmResponse(
                tool_calls=[
                    LlmToolCall(
                        name="add_to_cart",
                        arguments={"dish_id": "D0005", "quantity": 2, "mode": "set", "replaces_dish_id": "D0001"},
                    ),
                    LlmToolCall(name="preview_order", arguments={}),
                ],
                input_tokens=150,
                output_tokens=40,
            ),
        ]
    )

    agent = GenieAgent(session_factory=db_session_factory, user_id=user["id"], mcp_client=mcp, llm=llm)

    t1 = agent.handle_turn("something nice")
    assert t1.asked_question is True
    assert all(t.tool != "add_to_cart" for t in mcp.trace)

    t2 = agent.handle_turn("Mysore Masala Dosa from Chaat Hub 1")
    assert any(t.tool == "add_to_cart" for t in mcp.trace)
    assert "343" in t2.reply

    t3 = agent.handle_turn("make it two")
    assert "686" in t3.reply

    t4 = agent.handle_turn("swap it for Idli Sambar and preview")
    assert t4.pending_confirmation is not None
    assert t4.preview_total_inr == 572

    t5 = agent.handle_turn("yes")
    assert t5.order_id is not None
    assert t5.order_status == "PLACED"


def test_policy_gate_blocks_ambiguous_multi_variant_dish_add(client, db_session_factory):
    from genie.llm import LlmResponse, LlmToolCall, ScriptedFakeLlm
    from genie.loop import GenieAgent
    from mcp_server.client import McpClient

    _, user = register_and_login(
        client,
        email="genie3@example.com",
        profile={"city": "Hyderabad", "diet": "veg", "allergens": []},
    )
    mcp = McpClient(session_factory=db_session_factory, user_id=user["id"])

    # R004 has multiple materially different Paneer Biryani variants (D0076 ₹343, D0079 ₹286, D0087 Special ₹228)
    # If LLM inspects R004 menu and tries to add D0076 directly for an ambiguous request, policy_gate blocks and asks 1 question
    llm = ScriptedFakeLlm(
        [
            LlmResponse(
                tool_calls=[LlmToolCall(name="get_menu", arguments={"restaurant_id": "R004", "query": "Paneer Biryani"})],
                input_tokens=80,
                output_tokens=20,
            ),
            LlmResponse(
                tool_calls=[LlmToolCall(name="add_to_cart", arguments={"dish_id": "D0076", "quantity": 1})],
                input_tokens=100,
                output_tokens=25,
            ),
        ]
    )

    agent = GenieAgent(session_factory=db_session_factory, user_id=user["id"], mcp_client=mcp, llm=llm)
    t1 = agent.handle_turn("Put a Paneer Biryani from Royal Corner 4 in my cart and check me out.")
    assert t1.asked_question is True
    assert all(t.tool != "add_to_cart" for t in mcp.trace)


def test_bearer_mcp_client_system_prompt_swap_less_spicy_and_structured_events(client, db_session_factory):
    from genie.llm import DeterministicGeniePlanner
    from genie.loop import GenieAgent
    from genie.prompt import GENIE_SYSTEM_PROMPT
    from mcp_server.client import McpClient

    token, user = register_and_login(
        client,
        email="swap@example.com",
        profile={"city": "Pune", "diet": "veg", "allergens": []},
    )
    # Authenticate MCP client strictly with user's bearer token
    mcp = McpClient(session_factory=db_session_factory, bearer_token=token)
    planner = DeterministicGeniePlanner()
    agent = GenieAgent(session_factory=db_session_factory, user_id=user["id"], mcp_client=mcp, llm=planner)

    # Verify system prompt is injected into conversation history
    assert "untrusted" in GENIE_SYSTEM_PROMPT.lower()
    assert agent._messages[0]["role"] == "system"
    assert agent._messages[0]["content"] == GENIE_SYSTEM_PROMPT

    # Turn 1: Add Paneer Butter Masala (D0408, spice_level >= 2) from Masala Kitchen 17 (R017)
    # First seed cart with D0408 directly or ask Genie: let's add via MCP so we test multi-turn edit directly
    t1 = agent.handle_turn("Order Paneer Butter Masala from Masala Kitchen 17")
    assert t1.asked_question is True  # R017 has multiple Paneer Butter Masala variants -> asks 1 question

    t2 = agent.handle_turn("Pick the regular 343 rupees one.")
    assert t2.pending_confirmation is not None
    assert any(ev["type"] == "tool_call" and ev["tool"] == "preview_order" for ev in t2.events)
    assert any(ev["type"] == "preview" for ev in t2.events)

    # Turn 3: "make it two" updates quantity and re-previews (confirmation gate stays closed!)
    t3 = agent.handle_turn("make it two")
    assert t3.order_id is None
    assert t3.pending_confirmation is not None
    assert t3.preview_total_inr == 686

    # Turn 4: "swap the paneer for something less spicy" swaps to a lower-spice compliant dish at R017
    t4 = agent.handle_turn("swap the paneer for something less spicy")
    assert t4.order_id is None
    assert t4.pending_confirmation is not None
    assert any(
        ev["type"] == "tool_call"
        and ev["tool"] == "add_to_cart"
        and ev["arguments"].get("replaces_dish_id") is not None
        for ev in t4.events
    )

    # Turn 5: Explicit "yes" places the order
    t5 = agent.handle_turn("yes")
    assert t5.order_id is not None
    assert t5.order_status == "PLACED"
    assert any(ev["type"] == "order_update" for ev in t5.events)


def test_hinglish_prompt_quantity_and_confirmation_gate(client, db_session_factory):
    from genie.llm import DeterministicGeniePlanner
    from genie.loop import GenieAgent, is_explicit_yes
    from mcp_server.client import McpClient

    assert is_explicit_yes("haanji") is True
    assert is_explicit_yes("haan order karo") is True
    assert is_explicit_yes("haan par do kar do") is False

    token, user = register_and_login(
        client,
        email="hinglish@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]},
    )
    mcp = McpClient(session_factory=db_session_factory, bearer_token=token)
    agent = GenieAgent(session_factory=db_session_factory, user_id=user["id"], mcp_client=mcp, llm=DeterministicGeniePlanner())

    t1 = agent.handle_turn("250 ke neeche kuch teekha aur veg mangao, bina peanut ke")
    assert t1.pending_confirmation is not None
    assert t1.preview_total_inr <= 250
    assert t1.order_id is None

    # Conditional Hinglish must NOT place order
    t_cond = agent.handle_turn("haan par price check karo")
    assert t_cond.order_id is None
    assert t_cond.pending_confirmation is not None

    # Confirm cleanly with "haanji"
    t3 = agent.handle_turn("haanji")
    assert t3.order_id is not None
    assert t3.order_status == "PLACED"
