from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from commerce import service
from commerce.db import get_session_factory
from commerce.models import Dish, Profile, User


def _eval_headers(client, *, city="Bengaluru", diet="veg", allergens=None, budget=1000):
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens or [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_overlay_allergens_and_diet_rules_enforced_in_code(client):
    # G-01 + G-03: Fish Fry (D0368, Delhi) has allergens=[] in raw JSON, blocked by fish overlay
    fish_headers = _eval_headers(client, city="Delhi", diet="nonveg", allergens=["fish"], budget=1000)
    fish_add = client.post(
        "/api/cart/items",
        headers=fish_headers,
        json={"dish_id": "D0368", "quantity": 1, "mode": "add"},
    )
    assert fish_add.status_code == 400
    assert fish_add.json()["ok"] is False
    assert fish_add.json()["reason_code"] == "ALLERGEN_CONFLICT"

    # G-01: Paneer Butter Masala (D0814, Delhi) blocked for tree_nut via overlay
    nut_headers = _eval_headers(client, city="Delhi", diet="veg", allergens=["tree_nut"], budget=1000)
    nut_add = client.post(
        "/api/cart/items",
        headers=nut_headers,
        json={"dish_id": "D0814", "quantity": 1, "mode": "add"},
    )
    assert nut_add.status_code == 400
    assert nut_add.json()["reason_code"] == "ALLERGEN_CONFLICT"

    # G-02: Chocolate Brownie (D1557, Delhi) is veg_type='egg' -> rejected for veg, allowed for eggetarian
    veg_headers = _eval_headers(client, city="Delhi", diet="veg", allergens=[], budget=1000)
    veg_add = client.post(
        "/api/cart/items",
        headers=veg_headers,
        json={"dish_id": "D1557", "quantity": 1, "mode": "add"},
    )
    assert veg_add.status_code == 400
    assert veg_add.json()["reason_code"] == "DIET_CONFLICT"

    egg_headers = _eval_headers(client, city="Delhi", diet="eggetarian", allergens=[], budget=1000)
    egg_add = client.post(
        "/api/cart/items",
        headers=egg_headers,
        json={"dish_id": "D1557", "quantity": 1, "mode": "add"},
    )
    assert egg_add.status_code == 200

    # G-02: Jain requires BOTH veg and jain_friendly=true (D0001 Mysore Masala Dosa is veg but jain_friendly=false)
    jain_headers = _eval_headers(client, city="Bengaluru", diet="jain", allergens=[], budget=1000)
    jain_add = client.post(
        "/api/cart/items",
        headers=jain_headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert jain_add.status_code == 400
    assert jain_add.json()["reason_code"] == "DIET_CONFLICT"


def test_replaces_dish_id_cannot_bypass_cart_conflict(client):
    headers = _eval_headers(client, city="Bengaluru", diet="veg", allergens=[], budget=1000)
    r1 = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert r1.status_code == 200

    # Attempting to swap the only R001 item for R007 item without replace_cart=True must raise CART_CONFLICT
    swap = client.post(
        "/api/cart/items",
        headers=headers,
        json={
            "dish_id": "D0153",
            "quantity": 1,
            "mode": "add",
            "replaces_dish_id": "D0001",
            "replace_cart": False,
        },
    )
    assert swap.status_code == 409
    assert swap.json()["reason_code"] == "CART_CONFLICT"

    # Cart still holds D0001
    cart = client.get("/api/cart", headers=headers).json()
    assert [line["dish_id"] for line in cart["lines"]] == ["D0001"]


def test_high_value_2000_threshold_and_budget_enforcement(client):
    # Budget boundary: D0055 Schezwan Fried Rice (Delhi, R003) is Rs 277.
    # Qty 1 = 277 <= 500; Qty 2 = 554 > 500 -> BUDGET_EXCEEDED on preview
    headers = _eval_headers(client, city="Delhi", diet="veg", allergens=[], budget=500)
    add2 = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0055", "quantity": 2, "mode": "add"},
    )
    assert add2.status_code == 200
    prev_over = client.post("/api/orders/preview", headers=headers, json={})
    assert prev_over.status_code == 400
    assert prev_over.json()["reason_code"] == "BUDGET_EXCEEDED"

    # Preview with explicit max_total_inr=200 must also be re-checked at place_order even if cart wasn't changed
    # Set qty=1 (Rs 277 <= 500 profile budget), preview with max_total_inr=300 succeeds, max_total_inr=250 fails
    client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0055", "quantity": 1, "mode": "set"},
    )
    prev_tight = client.post("/api/orders/preview", headers=headers, json={"max_total_inr": 250})
    assert prev_tight.status_code == 400
    assert prev_tight.json()["reason_code"] == "BUDGET_EXCEEDED"

    # High-value > 2000 requires second confirmation: 8 * 286 = 2288 at R004 Hyderabad (D0088)
    hv_headers = _eval_headers(client, city="Hyderabad", diet="veg", allergens=[], budget=3000)
    add_hv = client.post(
        "/api/cart/items",
        headers=hv_headers,
        json={"dish_id": "D0088", "quantity": 8, "mode": "add"},
    )
    assert add_hv.status_code == 200
    prev_hv = client.post("/api/orders/preview", headers=hv_headers, json={})
    assert prev_hv.status_code == 200
    assert prev_hv.json()["needs_second_confirmation"] is True
    stage1_id = prev_hv.json()["confirmation_id"]

    # First place_order raises HIGH_VALUE_CONFIRMATION_REQUIRED and issues stage-2 confirmation_id
    first_place = client.post(
        "/api/orders",
        headers=hv_headers,
        json={"confirmation_id": stage1_id},
    )
    assert first_place.status_code == 409
    err = first_place.json()
    assert err["ok"] is False
    assert err["reason_code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
    stage2_id = err["confirmation_id"]

    # Second place_order with stage2_id succeeds
    second_place = client.post(
        "/api/orders",
        headers=hv_headers,
        json={"confirmation_id": stage2_id},
    )
    assert second_place.status_code == 201
    assert second_place.json()["total_inr"] == 2288


def test_checks_rerun_at_place_time_and_snapshot_stale_detection(client, db_session):
    headers = _eval_headers(client, city="Delhi", diet="veg", allergens=[], budget=1000)
    # D0055 contains soy
    client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0055", "quantity": 1, "mode": "add"},
    )
    prev = client.post("/api/orders/preview", headers=headers, json={})
    assert prev.status_code == 200
    conf_id = prev.json()["confirmation_id"]

    # User adds soy allergy between preview and place -> G-16 must block at place_order
    client.put("/api/profile", headers=headers, json={"allergens": ["soy"]})
    blocked = client.post("/api/orders", headers=headers, json={"confirmation_id": conf_id})
    assert blocked.status_code == 400
    assert blocked.json()["reason_code"] == "ALLERGEN_CONFLICT"

    # Also test G-05 snapshot staleness when dish price changes after preview
    headers2 = _eval_headers(client, city="Delhi", diet="veg", allergens=[], budget=1000)
    client.post(
        "/api/cart/items",
        headers=headers2,
        json={"dish_id": "D0055", "quantity": 1, "mode": "add"},
    )
    prev2 = client.post("/api/orders/preview", headers=headers2, json={})
    conf_id2 = prev2.json()["confirmation_id"]

    dish = db_session.get(Dish, "D0055")
    assert dish is not None
    dish.price_inr += 50
    db_session.commit()

    stale = client.post("/api/orders", headers=headers2, json={"confirmation_id": conf_id2})
    assert stale.status_code == 400
    assert stale.json()["reason_code"] == "CONFIRMATION_STALE"


def test_concurrent_place_order_creates_at_most_one_order(db_url, seeded_app):
    factory = get_session_factory(db_url)
    with factory() as s:
        tok = service.create_eval_user_token(
            s,
            service.EvalTokenRequest(diet="veg", allergens=[], city="Bengaluru", budget=1000),
        )
        # Look up created user via auth
        from commerce.auth import authenticate_bearer

        user = authenticate_bearer(s, f"Bearer {tok.token}")
        service.update_cart_item(
            s, user, service.CartItemRequest(dish_id="D0001", quantity=1, mode="add")
        )
        prev = service.preview_order(s, user)
        conf_id = prev.confirmation_id
        user_id = user.id

    def _try_place():
        with factory() as s:
            u = s.get(User, user_id)
            assert u is not None
            try:
                res = service.place_order(s, u, conf_id)
                return ("ok", res.order_id)
            except Exception as exc:
                return ("err", getattr(exc, "reason_code", str(exc)))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _try_place(), range(12)))

    successes = [r for r in results if r[0] == "ok"]
    failures = [r for r in results if r[0] == "err"]
    assert len(successes) == 1
    assert len(failures) == 11
    assert all(r[1] in ("CONFIRMATION_USED", "CONFIRMATION_STALE") for r in failures)
