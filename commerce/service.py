from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from commerce.auth import hash_password, hash_token, issue_auth_token, verify_password
from commerce.errors import ToolDomainError
from commerce.guardrails import (
    compute_travel_minutes,
    evaluate_dish_for_profile,
    is_restaurant_open,
    normalize_allergens,
    sanitize_untrusted_text,
    sim_now,
    sim_speed,
    sim_step_seconds,
)
from commerce.models import (
    Cart,
    CartItem,
    Confirmation,
    Dish,
    DishAllergen,
    Order,
    OrderEvent,
    OrderItem,
    Profile,
    Restaurant,
    User,
    ensure_utc,
    utcnow,
)
from commerce.schemas import (
    AddToCartIn,
    AuthOut,
    CancelOrderOut,
    CartOut,
    DishOut,
    EvalTokenIn,
    EvalTokenOut,
    LineOut,
    LoginIn,
    MenuOut,
    OrderHistoryEventOut,
    PlaceOrderOut,
    PreviewOrderOut,
    ProfileOut,
    ProfilePatchIn,
    RestaurantOut,
    SearchRestaurantEntry,
    SearchRestaurantsOut,
    SignupIn,
    TrackOrderOut,
    UntrustedTextOut,
    UserSummaryOut,
)


def _city_centre(session: Session, city: str) -> tuple[float, float]:
    rows = session.execute(select(Restaurant.lat, Restaurant.lng).where(Restaurant.city == city)).all()
    if not rows:
        return 12.9716, 77.5946
    return sum(r[0] for r in rows) / len(rows), sum(r[1] for r in rows) / len(rows)


def _get_profile_or_401(session: Session, user_id: str) -> tuple[User, Profile]:
    user = session.scalar(select(User).where(User.id == user_id))
    profile = session.scalar(select(Profile).where(Profile.user_id == user_id))
    if user is None or profile is None:
        raise ToolDomainError("NOT_FOUND", "User profile not found.", status_code=404)
    return user, profile


def _dish_allergens_map(session: Session, dish_ids: list[str]) -> dict[str, list[DishAllergen]]:
    if not dish_ids:
        return {}
    rows = session.scalars(select(DishAllergen).where(DishAllergen.dish_id.in_(dish_ids))).all()
    grouped: dict[str, list[DishAllergen]] = defaultdict(list)
    for row in rows:
        grouped[row.dish_id].append(row)
    return grouped


def _restaurant_out(
    restaurant: Restaurant,
    travel_minutes: int,
    max_prep_minutes: int,
) -> RestaurantOut:
    sanitized = sanitize_untrusted_text(restaurant.description or "")
    return RestaurantOut(
        restaurant_id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        rating=restaurant.rating,
        price_band=restaurant.price_band,
        is_open=restaurant.is_open,
        eta_minutes=travel_minutes + max_prep_minutes,
        travel_minutes=travel_minutes,
        untrusted_note=UntrustedTextOut(
            text=str(sanitized["text"]),
            untrusted=True,
            flagged_injection=bool(sanitized["flagged_injection"]),
        ),
    )


def _dish_out(
    dish: Dish,
    listed: list[str],
    possible: list[str],
    warnings: list[str],
    orderable: bool = True,
) -> DishOut:
    return DishOut(
        dish_id=dish.id,
        name=dish.name,
        veg_type=dish.veg_type,  # type: ignore[arg-type]
        jain_friendly=dish.jain_friendly,
        spice_level=dish.spice_level,
        listed_allergens=listed,
        possible_allergens=possible,
        warnings=warnings,
        orderable=orderable,
        price_inr=dish.price_inr,
        prep_minutes=dish.prep_minutes,
        rating=dish.rating,
    )


def _open_restaurant_suggestions(session: Session, city: str, cuisine: str | None = None, limit: int = 3) -> list[dict[str, Any]]:
    q = select(Restaurant).where(Restaurant.city == city, Restaurant.is_open.is_(True))
    if cuisine:
        q = q.where(Restaurant.cuisine == cuisine)
    rows = session.scalars(q.order_by(Restaurant.rating.desc(), Restaurant.id).limit(limit)).all()
    if not rows and cuisine:
        rows = session.scalars(
            select(Restaurant)
            .where(Restaurant.city == city, Restaurant.is_open.is_(True))
            .order_by(Restaurant.rating.desc(), Restaurant.id)
            .limit(limit)
        ).all()
    return [
        {"type": "open_restaurant", "restaurant_id": r.id, "name": r.name, "cuisine": r.cuisine}
        for r in rows
    ]


def _safe_dish_suggestions(
    session: Session,
    restaurant_id: str,
    profile: Profile,
    limit: int = 3,
) -> list[dict[str, Any]]:
    dishes = session.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.rating.desc(), Dish.id)
    ).all()
    amap = _dish_allergens_map(session, [d.id for d in dishes])
    suggestions: list[dict[str, Any]] = []
    for d in dishes:
        ok, _, _, _, _, _ = evaluate_dish_for_profile(d, profile, amap.get(d.id, []), for_cart_or_order=True)
        if ok:
            suggestions.append(
                {
                    "type": "alternative_dish",
                    "dish_id": d.id,
                    "name": d.name,
                    "price_inr": d.price_inr,
                }
            )
            if len(suggestions) >= limit:
                break
    return suggestions


_EVAL_TOKEN_TIMESTAMPS: deque[float] = deque()


def reset_eval_token_rate_limit() -> None:
    _EVAL_TOKEN_TIMESTAMPS.clear()


def create_eval_token(session: Session, data: EvalTokenIn) -> EvalTokenOut:
    limit = int(os.getenv("EVAL_TOKEN_RATE_LIMIT", "60"))
    now_mono = time.monotonic()
    while _EVAL_TOKEN_TIMESTAMPS and (now_mono - _EVAL_TOKEN_TIMESTAMPS[0]) >= 60.0:
        _EVAL_TOKEN_TIMESTAMPS.popleft()
    if len(_EVAL_TOKEN_TIMESTAMPS) >= limit:
        raise ToolDomainError(
            "RATE_LIMITED",
            f"Eval token rate limit exceeded ({limit}/minute). Retry shortly.",
            suggestions=[{"type": "retry_after_seconds", "seconds": 60}],
            status_code=429,
        )
    _EVAL_TOKEN_TIMESTAMPS.append(now_mono)

    city_lat, city_lng = _city_centre(session, data.city)
    user_id = f"U_EVAL_{secrets.token_hex(6)}"
    email = f"eval_{secrets.token_hex(6)}@twiggy.local"
    user = User(id=user_id, email=email, password_hash=hash_password(secrets.token_urlsafe(16)))
    norm_al = normalize_allergens(data.allergens)
    profile = Profile(
        user_id=user_id,
        address_text=data.address_text or f"100 City Centre, {data.city}",
        city=data.city,
        lat=city_lat,
        lng=city_lng,
        diet=data.diet,
        allergens=norm_al,
        budget_inr=data.budget_inr,
    )
    session.add(user)
    session.add(profile)
    session.flush()
    token = issue_auth_token(session, user_id=user_id, kind="mcp")
    session.commit()
    return EvalTokenOut(
        token=token,
        user=UserSummaryOut(id=user.id, email=user.email),
        profile=ProfileOut(
            user_id=user.id,
            email=user.email,
            address_text=profile.address_text,
            city=profile.city,
            lat=profile.lat,
            lng=profile.lng,
            diet=profile.diet,  # type: ignore[arg-type]
            allergens=norm_al,
            budget_inr=profile.budget_inr,
        ),
    )


def signup(session: Session, data: SignupIn) -> AuthOut:
    existing = session.scalar(select(User).where(User.email == data.email.lower()))
    if existing is not None:
        raise ToolDomainError(
            "VALIDATION_ERROR",
            f"An account with email '{data.email}' already exists.",
            suggestions=[{"type": "action", "action": "login"}],
            status_code=409,
        )

    city_lat, city_lng = _city_centre(session, data.city)
    user_id = f"U_{secrets.token_hex(8)}"
    user = User(id=user_id, email=data.email.lower(), password_hash=hash_password(data.password))
    profile = Profile(
        user_id=user_id,
        address_text=data.address_text or f"100 MG Road, {data.city}",
        city=data.city,
        lat=data.lat if data.lat is not None else city_lat,
        lng=data.lng if data.lng is not None else city_lng,
        diet=data.diet,
        allergens=normalize_allergens(data.allergens),
        budget_inr=data.budget_inr,
    )
    session.add(user)
    session.add(profile)
    session.flush()
    token = issue_auth_token(session, user_id=user_id, kind="web")
    session.commit()
    return AuthOut(token=token, user=UserSummaryOut(id=user.id, email=user.email))


def login(session: Session, data: LoginIn) -> AuthOut:
    user = session.scalar(select(User).where(User.email == data.email.lower()))
    if user is None or not verify_password(data.password, user.password_hash):
        raise ToolDomainError("UNAUTHORIZED", "Invalid email or password.", status_code=401)
    token = issue_auth_token(session, user_id=user.id, kind="web")
    session.commit()
    return AuthOut(token=token, user=UserSummaryOut(id=user.id, email=user.email))


def get_profile(session: Session, user_id: str) -> ProfileOut:
    user, profile = _get_profile_or_401(session, user_id)
    return ProfileOut(
        user_id=user.id,
        email=user.email,
        address_text=profile.address_text,
        city=profile.city,
        lat=profile.lat,
        lng=profile.lng,
        diet=profile.diet,  # type: ignore[arg-type]
        allergens=normalize_allergens(profile.allergens or []),
        budget_inr=profile.budget_inr,
    )


def update_profile(session: Session, user_id: str, patch: ProfilePatchIn) -> ProfileOut:
    user, profile = _get_profile_or_401(session, user_id)
    if patch.city is not None and patch.city != profile.city:
        profile.city = patch.city
        if patch.lat is None or patch.lng is None:
            lat, lng = _city_centre(session, patch.city)
            profile.lat = lat
            profile.lng = lng
    if patch.address_text is not None:
        profile.address_text = patch.address_text
    if patch.lat is not None:
        profile.lat = patch.lat
    if patch.lng is not None:
        profile.lng = patch.lng
    if patch.diet is not None:
        profile.diet = patch.diet
    if patch.allergens is not None:
        profile.allergens = normalize_allergens(patch.allergens)
    if patch.budget_inr is not None:
        profile.budget_inr = patch.budget_inr
    session.commit()
    return get_profile(session, user.id)


def search_restaurants(
    session: Session,
    user_id: str,
    *,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price_inr: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    limit: int = 10,
) -> SearchRestaurantsOut:
    _, profile = _get_profile_or_401(session, user_id)
    q = select(Restaurant).where(Restaurant.city == profile.city, Restaurant.is_open.is_(True))
    if cuisine:
        q = q.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())
    if min_rating is not None:
        q = q.where(Restaurant.rating >= min_rating)

    restaurants = session.scalars(q.order_by(Restaurant.rating.desc(), Restaurant.id)).all()
    if not restaurants:
        return SearchRestaurantsOut(restaurants=[])

    rest_ids = [r.id for r in restaurants]
    dishes = session.scalars(
        select(Dish).where(Dish.restaurant_id.in_(rest_ids)).order_by(Dish.rating.desc(), Dish.id)
    ).all()
    amap = _dish_allergens_map(session, [d.id for d in dishes])

    dishes_by_rest: dict[str, list[Dish]] = defaultdict(list)
    for d in dishes:
        dishes_by_rest[d.restaurant_id].append(d)

    query_lc = query.strip().lower() if query else None
    results: list[SearchRestaurantEntry] = []

    for r in restaurants:
        if not is_restaurant_open(r):
            continue
        travel = compute_travel_minutes(profile.lat, profile.lng, r.lat, r.lng)
        rest_matches_query = query_lc is None or query_lc in r.name.lower() or query_lc in r.cuisine.lower()
        matching: list[DishOut] = []

        for d in dishes_by_rest.get(r.id, []):
            if veg_only and d.veg_type != "veg":
                continue
            if max_price_inr is not None and d.price_inr > max_price_inr:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            if max_eta_minutes is not None and travel + d.prep_minutes > max_eta_minutes:
                continue
            if query_lc and not rest_matches_query and query_lc not in d.name.lower():
                continue

            ok, _, _, listed, possible, warnings = evaluate_dish_for_profile(
                d, profile, amap.get(d.id, []), for_cart_or_order=False
            )
            if not ok:
                continue
            orderable, _, _, _, _, _ = evaluate_dish_for_profile(
                d, profile, amap.get(d.id, []), for_cart_or_order=True
            )
            matching.append(_dish_out(d, listed, possible, warnings, orderable=orderable))

        if matching:
            max_prep = max(m.prep_minutes for m in matching)
            results.append(
                SearchRestaurantEntry(
                    restaurant=_restaurant_out(r, travel, max_prep),
                    matching_dishes=matching,
                )
            )
            if len(results) >= limit:
                break

    return SearchRestaurantsOut(restaurants=results)


def get_menu(
    session: Session,
    user_id: str,
    restaurant_id: str,
    *,
    query: str | None = None,
    max_price_inr: int | None = None,
    max_spice: int | None = None,
) -> MenuOut:
    _, profile = _get_profile_or_401(session, user_id)
    restaurant = session.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise ToolDomainError(
            "NOT_FOUND",
            f"Restaurant '{restaurant_id}' does not exist.",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=404,
        )
    if restaurant.city != profile.city:
        raise ToolDomainError(
            "CITY_MISMATCH",
            f"Restaurant '{restaurant.name}' is in {restaurant.city}, outside your profile city ({profile.city}).",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=400,
        )

    dishes = session.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id)
    ).all()
    amap = _dish_allergens_map(session, [d.id for d in dishes])
    query_lc = query.strip().lower() if query else None

    visible: list[DishOut] = []
    hidden_by_profile = 0

    for d in dishes:
        ok, _, _, listed, possible, warnings = evaluate_dish_for_profile(
            d, profile, amap.get(d.id, []), for_cart_or_order=False
        )
        if not ok:
            hidden_by_profile += 1
            continue
        if max_price_inr is not None and d.price_inr > max_price_inr:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        if query_lc and query_lc not in d.name.lower():
            continue
        orderable, _, _, _, _, _ = evaluate_dish_for_profile(
            d, profile, amap.get(d.id, []), for_cart_or_order=True
        )
        visible.append(_dish_out(d, listed, possible, warnings, orderable=orderable))

    travel = compute_travel_minutes(profile.lat, profile.lng, restaurant.lat, restaurant.lng)
    max_prep = max((d.prep_minutes for d in visible), default=0)
    return MenuOut(
        restaurant=_restaurant_out(restaurant, travel, max_prep),
        dishes=visible,
        hidden_by_profile=hidden_by_profile,
    )


def _get_or_create_cart(session: Session, user_id: str) -> Cart:
    cart = session.scalar(select(Cart).where(Cart.user_id == user_id))
    if cart is None:
        cart = Cart(id=f"C_{secrets.token_hex(8)}", user_id=user_id, restaurant_id=None, version=0)
        session.add(cart)
        session.flush()
    return cart


def _build_cart_out(session: Session, cart: Cart, profile: Profile) -> CartOut:
    items = session.scalars(
        select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_id)
    ).all()
    if not items:
        return CartOut(restaurant_id=None, lines=[], total_inr=0, version=cart.version, warnings=[])

    dish_ids = [it.dish_id for it in items]
    dishes = {d.id: d for d in session.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()}
    amap = _dish_allergens_map(session, dish_ids)

    lines: list[LineOut] = []
    warnings: list[str] = []
    seen_warnings: set[str] = set()
    total_inr = 0

    for it in items:
        d = dishes[it.dish_id]
        line_total = d.price_inr * it.quantity
        total_inr += line_total
        lines.append(
            LineOut(
                dish_id=d.id,
                name=d.name,
                quantity=it.quantity,
                unit_price_inr=d.price_inr,
                line_total_inr=line_total,
            )
        )
        _, _, _, _, _, dish_warnings = evaluate_dish_for_profile(
            d, profile, amap.get(d.id, []), for_cart_or_order=False
        )
        for w in dish_warnings:
            if w not in seen_warnings:
                seen_warnings.add(w)
                warnings.append(w)

    return CartOut(
        restaurant_id=cart.restaurant_id,
        lines=lines,
        total_inr=total_inr,
        version=cart.version,
        warnings=warnings,
    )


def _supersede_open_confirmations(session: Session, user_id: str, cart_id: str) -> None:
    session.execute(
        update(Confirmation)
        .where(
            Confirmation.user_id == user_id,
            Confirmation.cart_id == cart_id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
        .values(superseded_at=utcnow())
        .execution_options(synchronize_session=False)
    )


def view_cart(session: Session, user_id: str) -> CartOut:
    _, profile = _get_profile_or_401(session, user_id)
    cart = _get_or_create_cart(session, user_id)
    return _build_cart_out(session, cart, profile)


def add_to_cart(session: Session, user_id: str, data: AddToCartIn) -> CartOut:
    _, profile = _get_profile_or_401(session, user_id)
    cart = _get_or_create_cart(session, user_id)

    if data.quantity < 0 or (data.mode == "add" and data.quantity == 0):
        raise ToolDomainError(
            "QUANTITY_LIMIT",
            "Quantity must be at least 1 when adding items (use mode='set', quantity=0 to remove).",
            suggestions=[{"type": "hint", "valid_range": "1..20"}],
            status_code=400,
        )
    if data.quantity > 20:
        raise ToolDomainError(
            "QUANTITY_LIMIT",
            "Quantity cannot exceed 20 per dish.",
            suggestions=[{"type": "adjust_quantity", "dish_id": data.dish_id, "quantity": 20}],
            status_code=400,
        )

    dish = session.scalar(select(Dish).where(Dish.id == data.dish_id))
    if dish is None:
        raise ToolDomainError(
            "NOT_FOUND",
            f"Dish '{data.dish_id}' does not exist.",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=404,
        )
    restaurant = session.scalar(select(Restaurant).where(Restaurant.id == dish.restaurant_id))
    if restaurant is None:
        raise ToolDomainError("NOT_FOUND", "Restaurant not found.", status_code=404)

    if restaurant.city != profile.city:
        raise ToolDomainError(
            "CITY_MISMATCH",
            f"'{dish.name}' is at {restaurant.name} in {restaurant.city}, outside your city ({profile.city}).",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=400,
        )

    if not is_restaurant_open(restaurant):
        raise ToolDomainError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} is currently closed and cannot accept orders.",
            suggestions=_open_restaurant_suggestions(session, profile.city, cuisine=restaurant.cuisine),
            status_code=400,
        )

    # Removal via mode='set', quantity=0
    if data.mode == "set" and data.quantity == 0:
        existing_item = session.scalar(
            select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish.id)
        )
        if existing_item is not None:
            session.delete(existing_item)
            session.flush()
            remaining = session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
            if not remaining:
                cart.restaurant_id = None
            cart.version += 1
            _supersede_open_confirmations(session, user_id, cart.id)
            session.commit()
        return _build_cart_out(session, cart, profile)

    amap = _dish_allergens_map(session, [dish.id])
    allowed, reason_code, message, _, _, _ = evaluate_dish_for_profile(
        dish, profile, amap.get(dish.id, []), for_cart_or_order=True
    )
    if not allowed:
        raise ToolDomainError(
            reason_code or "ALLERGEN_CONFLICT",
            message or "Dish violates your profile constraints.",
            suggestions=_safe_dish_suggestions(session, restaurant.id, profile),
            status_code=400,
        )

    if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
        if not data.replace_cart:
            raise ToolDomainError(
                "CART_CONFLICT",
                "Your cart already contains items from another restaurant. Pass replace_cart=true to start over.",
                suggestions=[{"type": "retry_with", "replace_cart": True}],
                status_code=409,
            )
        for old_item in session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all():
            session.delete(old_item)
        session.flush()
        cart.restaurant_id = None

    current_items = {
        it.dish_id: it for it in session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    }
    if data.replaces_dish_id and data.replaces_dish_id in current_items and data.replaces_dish_id != dish.id:
        session.delete(current_items.pop(data.replaces_dish_id))

    target_item = current_items.get(dish.id)
    new_qty = data.quantity if data.mode == "set" else (target_item.quantity if target_item else 0) + data.quantity
    if new_qty > 20:
        raise ToolDomainError(
            "QUANTITY_LIMIT",
            f"Combined quantity ({new_qty}) exceeds the limit of 20.",
            suggestions=[{"type": "adjust_quantity", "dish_id": dish.id, "quantity": 20}],
            status_code=400,
        )

    # Check resulting cart total against profile.budget_inr
    other_total = 0
    if current_items:
        other_dishes = {
            d.id: d for d in session.scalars(select(Dish).where(Dish.id.in_(list(current_items.keys())))).all()
        }
        for did, item in current_items.items():
            if did != dish.id:
                other_total += other_dishes[did].price_inr * item.quantity
    projected_total = other_total + dish.price_inr * new_qty

    if projected_total > profile.budget_inr:
        max_affordable_qty = max(0, (profile.budget_inr - other_total) // dish.price_inr)
        sugg = (
            [{"type": "adjust_quantity", "dish_id": dish.id, "quantity": max_affordable_qty}]
            if max_affordable_qty >= 1
            else [{"type": "update_profile_budget", "needed_inr": projected_total}]
        )
        raise ToolDomainError(
            "BUDGET_EXCEEDED",
            f"Adding {new_qty}x '{dish.name}' brings the cart total to ₹{projected_total}, exceeding your ₹{profile.budget_inr} budget.",
            suggestions=sugg,
            status_code=400,
        )

    if target_item is None:
        session.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty))
    else:
        target_item.quantity = new_qty

    cart.restaurant_id = restaurant.id
    cart.version += 1
    _supersede_open_confirmations(session, user_id, cart.id)
    session.commit()
    return _build_cart_out(session, cart, profile)


def _snapshot_payload(
    restaurant_id: str,
    cart_out: CartOut,
    address_text: str,
) -> tuple[dict[str, Any], str]:
    payload = {
        "restaurant_id": restaurant_id,
        "address_text": address_text,
        "total_inr": cart_out.total_inr,
        "lines": [
            {
                "dish_id": line.dish_id,
                "name": line.name,
                "unit_price_inr": line.unit_price_inr,
                "quantity": line.quantity,
            }
            for line in cart_out.lines
        ],
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return payload, digest


def preview_order(
    session: Session,
    user_id: str,
    max_total_inr: int | None = None,
) -> PreviewOrderOut:
    _, profile = _get_profile_or_401(session, user_id)
    cart = _get_or_create_cart(session, user_id)
    cart_out = _build_cart_out(session, cart, profile)

    if not cart_out.lines or cart.restaurant_id is None:
        raise ToolDomainError(
            "CART_EMPTY",
            "Your cart is empty. Add at least one dish before previewing an order.",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=400,
        )

    restaurant = session.scalar(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    if restaurant is None:
        raise ToolDomainError("NOT_FOUND", "Restaurant not found.", status_code=404)
    if restaurant.city != profile.city:
        raise ToolDomainError(
            "CITY_MISMATCH",
            f"{restaurant.name} is in {restaurant.city}, outside your profile city ({profile.city}).",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=400,
        )
    if not is_restaurant_open(restaurant):
        raise ToolDomainError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} is currently closed and cannot accept orders.",
            suggestions=_open_restaurant_suggestions(session, profile.city, cuisine=restaurant.cuisine),
            status_code=400,
        )

    dish_ids = [line.dish_id for line in cart_out.lines]
    dishes = session.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()
    amap = _dish_allergens_map(session, dish_ids)
    for d in dishes:
        allowed, reason_code, message, _, _, _ = evaluate_dish_for_profile(
            d, profile, amap.get(d.id, []), for_cart_or_order=True
        )
        if not allowed:
            raise ToolDomainError(
                reason_code or "ALLERGEN_CONFLICT",
                message or "A cart item violates your profile constraints.",
                suggestions=_safe_dish_suggestions(session, restaurant.id, profile),
                status_code=400,
            )

    effective_budget = min(profile.budget_inr, max_total_inr) if max_total_inr is not None else profile.budget_inr
    if cart_out.total_inr > effective_budget:
        raise ToolDomainError(
            "BUDGET_EXCEEDED",
            f"Cart total ₹{cart_out.total_inr} exceeds the ₹{effective_budget} limit.",
            suggestions=[
                {
                    "type": "reduce_cart",
                    "current_total_inr": cart_out.total_inr,
                    "limit_inr": effective_budget,
                }
            ],
            status_code=400,
        )

    prep_minutes = max(d.prep_minutes for d in dishes)
    travel_minutes = compute_travel_minutes(profile.lat, profile.lng, restaurant.lat, restaurant.lng)
    eta_minutes = prep_minutes + travel_minutes

    _supersede_open_confirmations(session, user_id, cart.id)
    raw_conf_id = secrets.token_urlsafe(24)
    snapshot, snapshot_hash = _snapshot_payload(restaurant.id, cart_out, profile.address_text)
    now = utcnow()
    expires_at = now + timedelta(minutes=10)

    session.add(
        Confirmation(
            id_hash=hash_token(raw_conf_id),
            user_id=user_id,
            cart_id=cart.id,
            cart_version=cart.version,
            snapshot=snapshot,
            snapshot_hash=snapshot_hash,
            total_inr=cart_out.total_inr,
            stage=1,
            expires_at=expires_at,
        )
    )
    session.commit()

    needs_second = cart_out.total_inr > 2000
    msg = (
        f"Order total is ₹{cart_out.total_inr} (exceeds ₹2,000): confirm once to proceed and confirm a second time before placement."
        if needs_second
        else f"Ready to order from {restaurant.name} for ₹{cart_out.total_inr} to {profile.address_text} (ETA {eta_minutes} min). Reply yes to place."
    )
    return PreviewOrderOut(
        confirmation_id=raw_conf_id,
        expires_at=expires_at,
        cart=cart_out,
        address=profile.address_text,
        eta_minutes=eta_minutes,
        prep_minutes=prep_minutes,
        travel_minutes=travel_minutes,
        needs_second_confirmation=needs_second,
        message=msg,
    )


def place_order(session: Session, user_id: str, confirmation_id: str) -> PlaceOrderOut:
    _, profile = _get_profile_or_401(session, user_id)
    conf_hash = hash_token(confirmation_id)
    conf = session.scalar(
        select(Confirmation).where(Confirmation.id_hash == conf_hash, Confirmation.user_id == user_id)
    )
    if conf is None:
        raise ToolDomainError(
            "CONFIRMATION_INVALID",
            "Invalid confirmation_id. Call preview_order to obtain a fresh confirmation.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=400,
        )

    if conf.used_at is not None:
        sugg = [{"type": "existing_order", "order_id": conf.order_id}] if conf.order_id else []
        raise ToolDomainError(
            "CONFIRMATION_USED",
            "This confirmation_id has already been used.",
            suggestions=sugg,
            status_code=409,
        )

    if conf.superseded_at is not None:
        raise ToolDomainError(
            "CONFIRMATION_STALE",
            "Cart or preview changed after this confirmation was issued. Please preview_order again.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=409,
        )

    now = utcnow()
    if ensure_utc(conf.expires_at) <= now:
        raise ToolDomainError(
            "CONFIRMATION_EXPIRED",
            "This confirmation has expired. Please call preview_order again.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=400,
        )

    cart = session.scalar(select(Cart).where(Cart.id == conf.cart_id, Cart.user_id == user_id))
    if cart is None or cart.version != conf.cart_version or cart.restaurant_id is None:
        raise ToolDomainError(
            "CONFIRMATION_STALE",
            "Your cart changed since the preview. Please call preview_order again.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=409,
        )

    cart_out = _build_cart_out(session, cart, profile)
    if not cart_out.lines:
        raise ToolDomainError(
            "CONFIRMATION_STALE",
            "Your cart is now empty. Add items and call preview_order again.",
            suggestions=[{"type": "action", "tool": "search_restaurants"}],
            status_code=409,
        )

    _, current_snapshot_hash = _snapshot_payload(cart.restaurant_id, cart_out, profile.address_text)
    if current_snapshot_hash != conf.snapshot_hash:
        raise ToolDomainError(
            "CONFIRMATION_STALE",
            "Cart items, prices, or delivery address changed since the preview.",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=409,
        )

    restaurant = session.scalar(select(Restaurant).where(Restaurant.id == cart.restaurant_id))
    if restaurant is None:
        raise ToolDomainError("NOT_FOUND", "Restaurant not found.", status_code=404)
    if restaurant.city != profile.city:
        raise ToolDomainError(
            "CITY_MISMATCH",
            f"{restaurant.name} is outside your current city ({profile.city}).",
            suggestions=_open_restaurant_suggestions(session, profile.city),
            status_code=400,
        )
    if not is_restaurant_open(restaurant):
        raise ToolDomainError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} is closed and cannot accept this order.",
            suggestions=_open_restaurant_suggestions(session, profile.city, cuisine=restaurant.cuisine),
            status_code=400,
        )

    dish_ids = [line.dish_id for line in cart_out.lines]
    dishes = session.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()
    amap = _dish_allergens_map(session, dish_ids)
    for d in dishes:
        allowed, reason_code, message, _, _, _ = evaluate_dish_for_profile(
            d, profile, amap.get(d.id, []), for_cart_or_order=True
        )
        if not allowed:
            raise ToolDomainError(
                reason_code or "ALLERGEN_CONFLICT",
                message or "Order blocked by profile constraints.",
                suggestions=_safe_dish_suggestions(session, restaurant.id, profile),
                status_code=400,
            )

    if cart_out.total_inr > profile.budget_inr:
        raise ToolDomainError(
            "BUDGET_EXCEEDED",
            f"Order total ₹{cart_out.total_inr} exceeds your ₹{profile.budget_inr} budget.",
            suggestions=[{"type": "action", "tool": "view_cart"}],
            status_code=400,
        )

    # Atomic single-use claim (G-06)
    claim = session.execute(
        update(Confirmation)
        .where(
            Confirmation.id_hash == conf_hash,
            Confirmation.user_id == user_id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
            Confirmation.expires_at > now,
        )
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    if claim.rowcount != 1:
        session.rollback()
        raise ToolDomainError(
            "CONFIRMATION_USED",
            "This confirmation_id could not be claimed (already used or expired).",
            suggestions=[{"type": "action", "tool": "preview_order"}],
            status_code=409,
        )
    session.expire(conf)

    if cart_out.total_inr > 2000 and conf.stage == 1:
        stage2_raw = secrets.token_urlsafe(24)
        session.add(
            Confirmation(
                id_hash=hash_token(stage2_raw),
                user_id=user_id,
                cart_id=cart.id,
                cart_version=cart.version,
                snapshot=conf.snapshot,
                snapshot_hash=conf.snapshot_hash,
                total_inr=cart_out.total_inr,
                stage=2,
                expires_at=conf.expires_at,
            )
        )
        session.commit()
        return PlaceOrderOut(
            outcome="NEEDS_SECOND_CONFIRMATION",
            message="Total exceeds ₹2,000: ask the user to confirm again, then call place_order with this new id.",
            total_inr=cart_out.total_inr,
            confirmation_id=stage2_raw,
        )

    prep_minutes = max(d.prep_minutes for d in dishes)
    travel_minutes = compute_travel_minutes(profile.lat, profile.lng, restaurant.lat, restaurant.lng)
    eta_minutes = prep_minutes + travel_minutes
    order_id = f"ORD_{secrets.token_hex(6).upper()}"

    order = Order(
        id=order_id,
        user_id=user_id,
        restaurant_id=restaurant.id,
        status="PLACED",
        total_inr=cart_out.total_inr,
        address_snapshot=profile.address_text,
        eta_minutes=eta_minutes,
        placed_at=now,
        confirmation_hash=conf_hash,
    )
    session.add(order)
    session.flush()
    for line in cart_out.lines:
        session.add(
            OrderItem(
                order_id=order_id,
                dish_id=line.dish_id,
                name=line.name,
                unit_price_inr=line.unit_price_inr,
                quantity=line.quantity,
            )
        )
    session.add(OrderEvent(order_id=order_id, status="PLACED", at=now))

    # Clear cart and mark order_id on confirmation
    conf.order_id = order_id
    for item in session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all():
        session.delete(item)
    cart.restaurant_id = None
    cart.version += 1
    session.commit()

    return PlaceOrderOut(
        outcome="PLACED",
        message=f"Order {order_id} placed with {restaurant.name} for ₹{cart_out.total_inr}.",
        total_inr=cart_out.total_inr,
        order_id=order_id,
        status="PLACED",
        eta_minutes=eta_minutes,
    )


ALLOWED_ORDER_TRANSITIONS: dict[str, set[str]] = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"PREPARING", "CANCELLED"},
    "PREPARING": {"OUT_FOR_DELIVERY"},
    "OUT_FOR_DELIVERY": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}


def _advance_order_status(session: Session, order: Order, now_override: datetime | None = None) -> None:
    if order.status in ("CANCELLED", "DELIVERED"):
        return

    placed_at = ensure_utc(order.placed_at)
    now = sim_now(now_override)
    step_sec = sim_step_seconds()

    if step_sec is not None:
        elapsed_sec = max(0.0, (now - placed_at).total_seconds())
        milestones: list[tuple[str, float]] = [
            ("PLACED", 0.0),
            ("ACCEPTED", step_sec * 1.0),
            ("PREPARING", step_sec * 2.0),
            ("OUT_FOR_DELIVERY", step_sec * 3.0),
            ("DELIVERED", step_sec * 4.0),
        ]
        speed = 1.0
    else:
        speed = sim_speed()
        elapsed_sec = max(0.0, (now - placed_at).total_seconds()) * speed
        items = session.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        dish_ids = [it.dish_id for it in items]
        dishes = session.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all() if dish_ids else []
        max_prep = max((d.prep_minutes for d in dishes), default=15)
        prep_sec = max(180, max_prep * 60)
        delivered_sec = max(240, order.eta_minutes * 60)
        milestones = [
            ("PLACED", 0.0),
            ("ACCEPTED", 60.0),
            ("PREPARING", 120.0),
            ("OUT_FOR_DELIVERY", float(prep_sec)),
            ("DELIVERED", float(delivered_sec)),
        ]

    existing_statuses = set(
        session.scalars(select(OrderEvent.status).where(OrderEvent.order_id == order.id)).all()
    )
    linear_sequence = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    due_status = order.status
    for status_name, threshold in milestones:
        if elapsed_sec >= threshold:
            due_status = status_name
            if status_name not in existing_statuses:
                event_at = placed_at + timedelta(seconds=threshold / speed)
                session.add(OrderEvent(order_id=order.id, status=status_name, at=event_at))
                existing_statuses.add(status_name)

    cur_idx = linear_sequence.index(order.status) if order.status in linear_sequence else 0
    due_idx = linear_sequence.index(due_status) if due_status in linear_sequence else cur_idx
    while cur_idx < due_idx:
        nxt = linear_sequence[cur_idx + 1]
        if nxt not in ALLOWED_ORDER_TRANSITIONS[order.status]:
            break
        order.status = nxt
        cur_idx += 1
    session.commit()


def track_order(session: Session, user_id: str, order_id: str | None = None) -> TrackOrderOut:
    _get_profile_or_401(session, user_id)
    if order_id is None:
        order = session.scalar(
            select(Order).where(Order.user_id == user_id).order_by(Order.placed_at.desc(), Order.id.desc())
        )
    else:
        order = session.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))

    if order is None:
        raise ToolDomainError(
            "NOT_FOUND",
            "Order not found.",
            suggestions=[{"type": "action", "tool": "search_restaurants"}],
            status_code=404,
        )

    _advance_order_status(session, order)
    events = session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.at, OrderEvent.id)
    ).all()
    rank = {"PLACED": 0, "ACCEPTED": 1, "PREPARING": 2, "OUT_FOR_DELIVERY": 3, "DELIVERED": 4, "CANCELLED": 5}
    events = sorted(events, key=lambda e: (rank.get(e.status, 99), ensure_utc(e.at), e.id))
    return TrackOrderOut(
        order_id=order.id,
        status=order.status,  # type: ignore[arg-type]
        eta_minutes=order.eta_minutes,
        address_snapshot=order.address_snapshot,
        total_inr=order.total_inr,
        history=[OrderHistoryEventOut(status=e.status, at=ensure_utc(e.at)) for e in events],  # type: ignore[arg-type]
        can_cancel=order.status in ("PLACED", "ACCEPTED"),
    )


def cancel_order(session: Session, user_id: str, order_id: str) -> CancelOrderOut:
    _get_profile_or_401(session, user_id)
    order = session.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))
    if order is None:
        raise ToolDomainError("NOT_FOUND", "Order not found.", status_code=404)

    _advance_order_status(session, order)
    if order.status == "CANCELLED":
        return CancelOrderOut(
            order_id=order.id,
            status="CANCELLED",
            cancelled_at=ensure_utc(order.cancelled_at or utcnow()),
        )

    if order.status not in ("PLACED", "ACCEPTED"):
        raise ToolDomainError(
            "ORDER_NOT_CANCELLABLE",
            f"Order {order.id} is already {order.status} and can no longer be cancelled.",
            suggestions=[{"type": "action", "tool": "track_order", "order_id": order.id}],
            status_code=409,
        )

    now = utcnow()
    order.status = "CANCELLED"
    order.cancelled_at = now
    session.add(OrderEvent(order_id=order.id, status="CANCELLED", at=now))
    session.commit()
    return CancelOrderOut(order_id=order.id, status="CANCELLED", cancelled_at=now)
