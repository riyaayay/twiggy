from __future__ import annotations

import math


def _auth_with_coords(client, *, lat: float, lng: float, city="Bengaluru", diet="veg", allergens=None):
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": f"eta_{lat}_{lng}_{diet}@example.com",
            "password": "password-1234",
            "address_text": "100 MG Road, Bengaluru",
            "city": city,
            "lat": lat,
            "lng": lng,
            "diet": diet,
            "allergens": allergens or [],
            "budget_inr": 1000,
        },
    )
    assert resp.status_code == 201
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_hand_computed_eta_matches_exact_haversine_formula(client):
    # User at (12.9716, 77.5946); R001 is at (13.04221, 77.61355)
    # Distance = 8.1154655 km -> travel at 20 km/h = 24.346 min -> ceil = 25 min
    # D0001 prep_minutes = 10 -> total ETA = 10 + 25 = 35 minutes
    u_lat, u_lng = 12.9716, 77.5946
    r_lat, r_lng = 13.04221, 77.61355
    rad = math.pi / 180.0
    dlat = (r_lat - u_lat) * rad
    dlon = (r_lng - u_lng) * rad
    a = math.sin(dlat / 2) ** 2 + math.cos(u_lat * rad) * math.cos(r_lat * rad) * math.sin(dlon / 2) ** 2
    dist_km = 2 * 6371.0 * math.asin(math.sqrt(a))
    expected_travel = math.ceil((dist_km / 20.0) * 60.0)
    expected_eta = 10 + expected_travel
    assert expected_eta == 35

    headers = _auth_with_coords(client, lat=u_lat, lng=u_lng)

    # Add D0001 and verify preview_order ETA == 35
    add_resp = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": "D0001", "quantity": 1, "mode": "add"},
    )
    assert add_resp.status_code == 200
    prev_resp = client.post("/api/orders/preview", headers=headers, json={})
    assert prev_resp.status_code == 200
    assert prev_resp.json()["eta_minutes"] == expected_eta

    # Search with max_eta_minutes=34 excludes R001 for D0001 when querying Mysore Masala Dosa?
    # Note: R001 has D0001 (prep 10), D0012 (prep 28), D0025 (prep 25), so fastest matching dish prep is 10 -> ETA 35.
    r34 = client.get(
        "/api/restaurants/search",
        headers=headers,
        params={"query": "Mysore Masala Dosa", "cuisine": "South Indian", "max_eta_minutes": 34},
    )
    assert r34.status_code == 200
    ids_34 = [item["restaurant"]["restaurant_id"] for item in r34.json()["restaurants"]]
    assert "R001" not in ids_34

    r35 = client.get(
        "/api/restaurants/search",
        headers=headers,
        params={"query": "Mysore Masala Dosa", "cuisine": "South Indian", "max_eta_minutes": 35},
    )
    assert r35.status_code == 200
    r001_hits = [item for item in r35.json()["restaurants"] if item["restaurant"]["restaurant_id"] == "R001"]
    assert len(r001_hits) == 1
    assert r001_hits[0]["restaurant"]["eta_minutes"] == 35


def test_search_filters_and_no_description_leak(client):
    resp = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    )
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}

    s = client.get(
        "/api/restaurants/search",
        headers=headers,
        params={
            "cuisine": "Desserts",
            "veg_only": True,
            "max_price_inr": 150,
            "min_rating": 4.0,
            "limit": 10,
        },
    )
    assert s.status_code == 200
    restaurants = s.json()["restaurants"]
    assert len(restaurants) > 0
    for entry in restaurants:
        r = entry["restaurant"]
        assert "description" not in r
        assert r["city"] == "Bengaluru"
        assert r["cuisine"] == "Desserts"
        assert r["rating"] >= 4.0
        for dish in entry["matching_dishes"]:
            assert dish["veg_type"] == "veg"
            assert dish["price_inr"] <= 150


def test_unverifiable_allergen_fails_closed(client):
    resp = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["sesame"], "city": "Bengaluru", "budget": 500},
    )
    headers = {"Authorization": f"Bearer {resp.json()['token']}"}

    s = client.get("/api/restaurants/search", headers=headers, params={"query": "Dosa"})
    assert s.status_code == 422
    err = s.json()
    assert err["ok"] is False
    assert err["reason_code"] == "UNVERIFIABLE_ALLERGEN"
    assert "sesame" in err["message"].lower()
    assert isinstance(err["suggestions"], list) and len(err["suggestions"]) > 0
