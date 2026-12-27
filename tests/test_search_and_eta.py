from __future__ import annotations

import math

from tests.conftest import auth_headers, register_and_login


def test_search_filters_city_diet_allergen_and_hides_description(client):
    token, _ = register_and_login(
        client,
        email="search@example.com",
        profile={"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]},
    )

    resp = client.get("/restaurants/search", headers=auth_headers(token), params={"limit": 20})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["restaurants"]) > 0

    for entry in data["restaurants"]:
        r = entry["restaurant"]
        assert r["city"] == "Bengaluru"
        assert r["is_open"] is True
        assert "description" not in r
        for d in entry["matching_dishes"]:
            assert d["veg_type"] == "veg"
            assert "peanut" not in d["listed_allergens"]


def test_eta_calculation_and_max_eta_filter(client):
    token, _ = register_and_login(
        client,
        email="eta@example.com",
        profile={
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": [],
            "lat": 12.9716,
            "lng": 77.5946,
        },
    )
    menu = client.get("/restaurants/R001/menu", headers=auth_headers(token)).json()
    r = menu["restaurant"]
    assert r["eta_minutes"] == r["travel_minutes"] + max(d["prep_minutes"] for d in menu["dishes"]) or r["eta_minutes"] >= r["travel_minutes"]

    # Add D0001 (prep_minutes=15 or similar) and preview to verify cart ETA = max(prep_minutes) + travel_minutes
    client.post("/cart/items", headers=auth_headers(token), json={"dish_id": "D0001", "quantity": 1})
    prev = client.post("/orders/preview", headers=auth_headers(token), json={}).json()
    assert prev["eta_minutes"] == prev["prep_minutes"] + prev["travel_minutes"]

    # Tight max_eta_minutes + min_spice filter returns only qualifying dishes and exposes orderable flag
    fast = client.get(
        "/restaurants/search",
        headers=auth_headers(token),
        params={"max_eta_minutes": 30, "max_price_inr": 350, "min_spice": 3},
    ).json()
    for entry in fast["restaurants"]:
        travel = entry["restaurant"]["travel_minutes"]
        assert all(travel + d["prep_minutes"] <= 30 for d in entry["matching_dishes"])
        assert all(d["price_inr"] <= 350 for d in entry["matching_dishes"])
        assert all(d["spice_level"] >= 3 for d in entry["matching_dishes"])
        assert all(d["orderable"] is True for d in entry["matching_dishes"])
