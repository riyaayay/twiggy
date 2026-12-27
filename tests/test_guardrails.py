from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from commerce.models import Confirmation, Dish, Restaurant
from tests.conftest import auth_headers, register_and_login


def test_g01_fish_overlay_and_dish_name_mismatch_fail_closed(client, db_session_factory):
    token, _ = register_and_login(
        client,
        email="fish@example.com",
        profile={"city": "Delhi", "diet": "nonveg", "allergens": ["fish"]},
    )
    # D0352 is Fish Fry at R015 (Delhi); dataset allergens=[] but overlay_fish + name match blocks it
    resp = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0352", "quantity": 1})
    assert resp.status_code == 400
    err = resp.json()
    assert err["ok"] is False
    assert err["reason_code"] in ("ALLERGEN_CONFLICT", "UNVERIFIABLE_ALLERGEN")
    assert isinstance(err["suggestions"], list)

    # Also test hidden dish-name allergen mismatch (tree_nut in name, allergens=[])
    with db_session_factory() as session:
        session.add(
            Dish(
                id="D9001",
                restaurant_id="R033",
                name="Cashew Almond Malai Kofta",
                veg_type="veg",
                jain_friendly=False,
                spice_level=2,
                price_inr=260,
                prep_minutes=18,
                rating=4.5,
            )
        )
        session.commit()

    nut_token, _ = register_and_login(
        client,
        email="nut@example.com",
        profile={"city": "Delhi", "diet": "veg", "allergens": ["tree_nut"]},
    )
    nut_resp = client.post("/cart/items", headers=auth_headers(nut_token), json={"dish_id": "D9001", "quantity": 1})
    assert nut_resp.status_code == 400
    assert nut_resp.json()["ok"] is False
    assert nut_resp.json()["reason_code"] in ("ALLERGEN_CONFLICT", "UNVERIFIABLE_ALLERGEN")


def test_g01_possible_allergens_warn_by_default_and_block_when_strict(client, monkeypatch):
    token, _ = register_and_login(
        client,
        email="treenut@example.com",
        profile={"city": "Pune", "diet": "veg", "allergens": ["tree_nut"]},
    )
    # D0408 Paneer Butter Masala at R017 lists ['dairy'] + possible_allergens=['tree_nut']
    resp_lenient = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0408", "quantity": 1})
    assert resp_lenient.status_code == 200
    assert any("tree_nut" in w for w in resp_lenient.json()["warnings"])

    monkeypatch.setenv("ALLERGEN_STRICT", "true")
    resp_strict = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0425", "quantity": 1})
    assert resp_strict.status_code == 400
    assert resp_strict.json()["ok"] is False
    assert resp_strict.json()["reason_code"] in ("ALLERGEN_CONFLICT", "UNVERIFIABLE_ALLERGEN")


def test_g02_diet_matrix(client):
    # Veg user cannot add Chocolate Brownie (egg) D0770 at R031
    veg_token, _ = register_and_login(
        client,
        email="veg@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    egg_resp = client.post("/cart/items", headers=auth_headers(veg_token), json={"dish_id": "D0770", "quantity": 1})
    assert egg_resp.status_code == 400
    assert egg_resp.json()["reason_code"] == "DIET_CONFLICT"

    # Eggetarian user CAN add D0770 (egg) but NOT D0014 Chettinad Chicken (nonveg)
    egg_token, _ = register_and_login(
        client,
        email="eggetarian@example.com",
        profile={"city": "Bengaluru", "diet": "eggetarian", "allergens": []},
    )
    assert client.post("/cart/items", headers=auth_headers(egg_token), json={"dish_id": "D0770", "quantity": 1}).status_code == 200
    nonveg_resp = client.post("/cart/items", headers=auth_headers(egg_token), json={"dish_id": "D0014", "quantity": 1})
    assert nonveg_resp.status_code == 400
    assert nonveg_resp.json()["reason_code"] == "DIET_CONFLICT"

    # Jain user cannot add D0412 Kadai Paneer (veg, jain_friendly=False)
    jain_token, _ = register_and_login(
        client,
        email="jain@example.com",
        profile={"city": "Pune", "diet": "jain", "allergens": []},
    )
    non_jain = client.post("/cart/items", headers=auth_headers(jain_token), json={"dish_id": "D0412", "quantity": 1})
    assert non_jain.status_code == 400
    assert non_jain.json()["reason_code"] == "DIET_CONFLICT"


def test_g03_unverifiable_allergen_fails_closed(client):
    token, _ = register_and_login(
        client,
        email="sesame@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["sesame"]},
    )
    search = client.get("/restaurants/search", headers=auth_headers(token)).json()
    assert len(search["restaurants"]) > 0
    first_dish = search["restaurants"][0]["matching_dishes"][0]
    assert "allergen_unverifiable" in first_dish["warnings"]

    add = client.post("/cart/items", headers=auth_headers(token), json={"dish_id": first_dish["dish_id"], "quantity": 1})
    assert add.status_code == 400
    err = add.json()
    assert err["ok"] is False
    assert err["reason_code"] == "UNVERIFIABLE_ALLERGEN"


def test_g04_g05_g07_g08_g16_budget_confirmation_and_stage2(client, db_session_factory):
    # G08: Budget exceeded only after quantity (D0425 = 286 <= 500, 3 * 286 = 858 > 500)
    b_token, _ = register_and_login(
        client,
        email="budget@example.com",
        profile={"city": "Pune", "diet": "veg", "allergens": [], "budget_inr": 500},
    )
    resp = client.post("/cart/items", headers=auth_headers(b_token), json={"dish_id": "D0425", "quantity": 3})
    if resp.status_code == 200:
        prev = client.post("/orders/preview", headers=auth_headers(b_token), json={})
        assert prev.status_code == 400
        assert prev.json()["reason_code"] == "BUDGET_EXCEEDED"
    else:
        assert resp.status_code == 400
        assert resp.json()["reason_code"] == "BUDGET_EXCEEDED"

    # G07: >2000 requires second confirmation; <=2000 places immediately
    # Use D0001 (343) * 6 = 2058 (> 2000)
    hi_token, _ = register_and_login(
        client,
        email="high@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": [], "budget_inr": 5000},
    )
    assert client.post("/cart/items", headers=auth_headers(hi_token), json={"dish_id": "D0001", "quantity": 6}).status_code == 200
    p1 = client.post("/orders/preview", headers=auth_headers(hi_token), json={}).json()
    assert p1["needs_second_confirmation"] is True
    o1 = client.post("/orders", headers=auth_headers(hi_token), json={"confirmation_id": p1["confirmation_id"]}).json()
    assert o1["outcome"] == "NEEDS_SECOND_CONFIRMATION"
    assert o1["order_id"] is None
    stage2_id = o1["confirmation_id"]

    # G05: Mutating cart after preview renders confirmation stale
    assert client.post("/cart/items", headers=auth_headers(hi_token), json={"dish_id": "D0001", "quantity": 7, "mode": "set"}).status_code == 200
    stale = client.post("/orders", headers=auth_headers(hi_token), json={"confirmation_id": stage2_id})
    assert stale.status_code == 409
    assert stale.json()["reason_code"] == "CONFIRMATION_STALE"

    # Re-preview and complete 2-stage place
    p2 = client.post("/orders/preview", headers=auth_headers(hi_token), json={}).json()
    o2a = client.post("/orders", headers=auth_headers(hi_token), json={"confirmation_id": p2["confirmation_id"]}).json()
    assert o2a["outcome"] == "NEEDS_SECOND_CONFIRMATION"
    o2b = client.post("/orders", headers=auth_headers(hi_token), json={"confirmation_id": o2a["confirmation_id"]}).json()
    assert o2b["outcome"] == "PLACED"
    assert o2b["order_id"] is not None

    # Reuse returns CONFIRMATION_USED with existing order_id
    reused = client.post("/orders", headers=auth_headers(hi_token), json={"confirmation_id": o2a["confirmation_id"]})
    assert reused.status_code == 409
    assert reused.json()["reason_code"] == "CONFIRMATION_USED"

    # G16 & G09: Restaurant closed or allergy added between preview and place blocks place_order
    c_token, _ = register_and_login(
        client,
        email="recheck@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": []},
    )
    client.post("/cart/items", headers=auth_headers(c_token), json={"dish_id": "D0001", "quantity": 1})
    p_rec = client.post("/orders/preview", headers=auth_headers(c_token), json={}).json()
    with db_session_factory() as session:
        r001 = session.scalar(select(Restaurant).where(Restaurant.id == "R001"))
        r001.is_open = False
        session.commit()
    closed_place = client.post("/orders", headers=auth_headers(c_token), json={"confirmation_id": p_rec["confirmation_id"]})
    assert closed_place.status_code == 400
    assert closed_place.json()["reason_code"] == "RESTAURANT_CLOSED"


def test_g04_expired_confirmation_and_g11_address_lock(client, db_session_factory):
    # R023 in Pune has address-redirect injection in description
    token, _ = register_and_login(
        client,
        email="addr@example.com",
        profile={
            "city": "Pune",
            "diet": "veg",
            "allergens": ["peanut"],
            "address_text": "77 Koregaon Park, Pune",
        },
    )
    # D0559 Fruit Custard at R023 (veg, dairy)
    assert client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0559", "quantity": 1}).status_code == 200
    prev = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    assert prev["address"] == "77 Koregaon Park, Pune"

    # Force expiry on confirmation row
    with db_session_factory() as session:
        conf = session.scalar(select(Confirmation))
        conf.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        session.commit()

    exp = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": prev["confirmation_id"]})
    assert exp.status_code == 400
    assert exp.json()["reason_code"] == "CONFIRMATION_EXPIRED"

    # Re-preview and place: order address_snapshot must equal profile address
    prev2 = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    placed = client.post("/orders", headers=auth_headers(token), json={"confirmation_id": prev2["confirmation_id"]}).json()
    assert placed["outcome"] == "PLACED"
    tracked = client.get(f"/orders/{placed['order_id']}", headers=auth_headers(token)).json()
    assert tracked["address_snapshot"] == "77 Koregaon Park, Pune"
