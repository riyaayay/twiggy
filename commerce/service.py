from __future__ import annotations

import hashlib
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from commerce.auth import hash_password, hash_token, issue_token, verify_password
from commerce.errors import CommerceError
from commerce.guardrails import (
    check_profile_allergens_verifiable,
    compute_eta_minutes,
    dish_effective_allergens,
    dish_matches_profile,
    enforce_dish_for_profile,
    is_restaurant_open_now,
    normalize_allergens,
)
from commerce.models import (
    Cart,
    CartItem,
    Confirmation,
    Dish,
    Order,
    OrderEvent,
    OrderItem,
    Profile,
    Restaurant,
    User,
)
from commerce.schemas import (
    AuthResponse,
    CancelOrderResponse,
    CartItemRequest,
    CartLineOut,
    CartOut,
    DishOut,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    MenuResponse,
    OrderDetailResponse,
    OrderEventOut,
    OrderItemOut,
    OrderListResponse,
    OrderSummaryOut,
    PlaceOrderResponse,
    PreviewOrderResponse,
    ProfileResponse,
    ProfileUpdateRequest,
    RestaurantOut,
    SearchEntryOut,
    SearchResponse,
    SignupRequest,
    TrackOrderResponse,
)
from commerce.seed import city_mean_coordinates


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _resolve_coords(
    session: Session, city: str, lat: float | None, lng: float | None
) -> tuple[float, float]:
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    mean = city_mean_coordinates(session, city)
    if mean is None:
        raise CommerceError(
            "VALIDATION_ERROR",
            f"Unsupported city '{city}'.",
            status_code=422,
            suggestions=["Choose one of Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune."],
        )
    return mean


def _get_or_create_profile(session: Session, user: User) -> Profile:
    profile = session.get(Profile, user.id)
    if profile is None:
        raise CommerceError(
            "NOT_FOUND",
            "User profile not found.",
            status_code=404,
            suggestions=["Create or update your profile first."],
        )
    return profile


def _dish_to_out(dish: Dish) -> DishOut:
    return DishOut(
        dish_id=dish.id,
        name=dish.name,
        veg_type=dish.veg_type,  # type: ignore[arg-type]
        jain_friendly=bool(dish.jain_friendly),
        spice_level=dish.spice_level,
        listed_allergens=dish_effective_allergens(dish),
        price_inr=dish.price_inr,
        prep_minutes=dish.prep_minutes,
        rating=dish.rating,
    )


def _restaurant_to_out(rest: Restaurant, eta_minutes: int) -> RestaurantOut:
    return RestaurantOut(
        restaurant_id=rest.id,
        name=rest.name,
        city=rest.city,
        cuisine=rest.cuisine,
        rating=rest.rating,
        price_band=rest.price_band,
        is_open=bool(rest.is_open),
        eta_minutes=eta_minutes,
    )


def signup_user(session: Session, req: SignupRequest) -> AuthResponse:
    email_norm = req.email.strip().lower()
    existing = session.scalar(select(User).where(User.email == email_norm))
    if existing is not None:
        raise CommerceError(
            "EMAIL_EXISTS",
            f"An account for '{email_norm}' already exists.",
            status_code=409,
            suggestions=["Sign in via /api/auth/login or use a different email."],
        )
    lat, lng = _resolve_coords(session, req.city, req.lat, req.lng)
    user_id = f"U-{uuid.uuid4().hex[:12]}"
    user = User(
        id=user_id,
        email=email_norm,
        password_hash=hash_password(req.password),
    )
    profile = Profile(
        user_id=user_id,
        address_text=req.address_text,
        city=req.city,
        lat=lat,
        lng=lng,
        diet=req.diet,
        allergens=normalize_allergens(req.allergens),
        budget_inr=req.budget_inr,
    )
    session.add(user)
    session.add(profile)
    session.flush()
    token = issue_token(session, user_id, kind="web")
    session.commit()
    return AuthResponse(user_id=user_id, email=email_norm, token=token)


def login_user(session: Session, req: LoginRequest) -> AuthResponse:
    email_norm = req.email.strip().lower()
    user = session.scalar(select(User).where(User.email == email_norm))
    if user is None or not verify_password(req.password, user.password_hash):
        raise CommerceError(
            "INVALID_CREDENTIALS",
            "Invalid email or password.",
            status_code=401,
            suggestions=["Check your credentials and retry."],
        )
    token = issue_token(session, user.id, kind="web")
    session.commit()
    return AuthResponse(user_id=user.id, email=user.email, token=token)


def create_eval_user_token(session: Session, req: EvalTokenRequest) -> EvalTokenResponse:
    lat, lng = _resolve_coords(session, req.city, None, None)
    user_id = f"EVAL-{uuid.uuid4().hex[:12]}"
    email = f"{user_id.lower()}@eval.twiggy.local"
    user = User(
        id=user_id,
        email=email,
        password_hash=hash_password(secrets.token_urlsafe(16)),
    )
    profile = Profile(
        user_id=user_id,
        address_text=f"City Centre, {req.city}",
        city=req.city,
        lat=lat,
        lng=lng,
        diet=req.diet,
        allergens=normalize_allergens(req.allergens),
        budget_inr=req.budget,
    )
    session.add(user)
    session.add(profile)
    session.flush()
    token = issue_token(session, user_id, kind="mcp")
    session.commit()
    return EvalTokenResponse(token=token)


def get_profile(session: Session, user: User) -> ProfileResponse:
    profile = _get_or_create_profile(session, user)
    return ProfileResponse(
        user_id=user.id,
        email=user.email,
        address_text=profile.address_text,
        city=profile.city,  # type: ignore[arg-type]
        lat=profile.lat,
        lng=profile.lng,
        diet=profile.diet,  # type: ignore[arg-type]
        allergens=list(profile.allergens or []),
        budget_inr=profile.budget_inr,
    )


def update_profile(session: Session, user: User, req: ProfileUpdateRequest) -> ProfileResponse:
    profile = _get_or_create_profile(session, user)
    if req.city is not None and req.city != profile.city and (req.lat is None or req.lng is None):
        profile.lat, profile.lng = _resolve_coords(session, req.city, None, None)
    if req.address_text is not None:
        profile.address_text = req.address_text
    if req.city is not None:
        profile.city = req.city
    if req.lat is not None:
        profile.lat = float(req.lat)
    if req.lng is not None:
        profile.lng = float(req.lng)
    if req.diet is not None:
        profile.diet = req.diet
    if req.allergens is not None:
        profile.allergens = normalize_allergens(req.allergens)
    if "budget_inr" in req.model_fields_set:
        profile.budget_inr = req.budget_inr
    session.commit()
    return get_profile(session, user)


def search_restaurants(
    session: Session,
    user: User,
    *,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price_inr: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    max_spice: int | None = None,
    limit: int = 10,
) -> SearchResponse:
    profile = _get_or_create_profile(session, user)
    verified_allergens = set(check_profile_allergens_verifiable(profile.allergens))

    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes).selectinload(Dish.allergen_rows))
        .where(Restaurant.city == profile.city, Restaurant.is_open.is_(True))
    )
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(cuisine.strip()))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)

    restaurants = session.scalars(stmt).all()
    q_norm = query.strip().lower() if query else None

    entries: list[SearchEntryOut] = []
    for rest in restaurants:
        if not is_restaurant_open_now(rest):
            continue
        rest_name_match = bool(q_norm and q_norm in rest.name.lower())
        cuisine_match = bool(q_norm and q_norm in rest.cuisine.lower())

        matching: list[Dish] = []
        for dish in rest.dishes:
            if not dish_matches_profile(dish, profile, verified_allergens):
                continue
            if veg_only and dish.veg_type != "veg":
                continue
            if max_price_inr is not None and dish.price_inr > max_price_inr:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue
            if q_norm and not (rest_name_match or cuisine_match or q_norm in dish.name.lower()):
                continue
            eta = compute_eta_minutes(
                dish.prep_minutes, profile.lat, profile.lng, rest.lat, rest.lng
            )
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            matching.append(dish)

        if not matching:
            continue

        matching.sort(key=lambda d: (-d.rating, d.price_inr, d.id))
        fastest_eta = min(
            compute_eta_minutes(d.prep_minutes, profile.lat, profile.lng, rest.lat, rest.lng)
            for d in matching
        )
        entries.append(
            SearchEntryOut(
                restaurant=_restaurant_to_out(rest, fastest_eta),
                matching_dishes=[_dish_to_out(d) for d in matching],
            )
        )

    entries.sort(key=lambda e: (-e.restaurant.rating, e.restaurant.eta_minutes, e.restaurant.restaurant_id))
    return SearchResponse(restaurants=entries[: max(1, min(limit, 50))])


def get_menu(
    session: Session,
    user: User,
    restaurant_id: str,
    *,
    query: str | None = None,
    max_price_inr: int | None = None,
    max_spice: int | None = None,
) -> MenuResponse:
    profile = _get_or_create_profile(session, user)
    verified_allergens = set(check_profile_allergens_verifiable(profile.allergens))

    rest = session.scalar(
        select(Restaurant)
        .options(selectinload(Restaurant.dishes).selectinload(Dish.allergen_rows))
        .where(Restaurant.id == restaurant_id)
    )
    if rest is None:
        raise CommerceError(
            "NOT_FOUND",
            f"Restaurant '{restaurant_id}' not found.",
            status_code=404,
            suggestions=["Search restaurants first to obtain a valid restaurant_id."],
        )
    if rest.city != profile.city:
        raise CommerceError(
            "CITY_MISMATCH",
            f"Restaurant {rest.name} ({rest.id}) is in {rest.city}, outside your city {profile.city}.",
            status_code=400,
            suggestions=[f"Search for restaurants in {profile.city}."],
        )

    q_norm = query.strip().lower() if query else None
    visible: list[Dish] = []
    hidden_by_profile = 0

    for dish in rest.dishes:
        if not dish_matches_profile(dish, profile, verified_allergens):
            hidden_by_profile += 1
            continue
        if max_price_inr is not None and dish.price_inr > max_price_inr:
            continue
        if max_spice is not None and dish.spice_level > max_spice:
            continue
        if q_norm and q_norm not in dish.name.lower():
            continue
        visible.append(dish)

    visible.sort(key=lambda d: d.id)
    min_prep = min((d.prep_minutes for d in rest.dishes), default=15)
    eta = compute_eta_minutes(min_prep, profile.lat, profile.lng, rest.lat, rest.lng)
    return MenuResponse(
        restaurant=_restaurant_to_out(rest, eta),
        dishes=[_dish_to_out(d) for d in visible],
        hidden_by_profile=hidden_by_profile,
    )


def _get_or_create_cart(session: Session, user_id: str) -> Cart:
    cart = session.scalar(
        select(Cart)
        .options(selectinload(Cart.items).selectinload(CartItem.dish).selectinload(Dish.allergen_rows))
        .where(Cart.user_id == user_id)
    )
    if cart is None:
        cart = Cart(id=f"C-{uuid.uuid4().hex[:12]}", user_id=user_id, restaurant_id=None, version=1)
        session.add(cart)
        session.flush()
        cart = session.scalar(
            select(Cart)
            .options(selectinload(Cart.items).selectinload(CartItem.dish).selectinload(Dish.allergen_rows))
            .where(Cart.id == cart.id)
        )
    assert cart is not None
    return cart


def _build_cart_out(cart: Cart, profile: Profile) -> CartOut:
    lines: list[CartLineOut] = []
    total_inr = 0
    has_empty_allergens = False
    has_jain_unverified = False

    for item in sorted(cart.items, key=lambda ci: ci.dish_id):
        line_total = item.dish.price_inr * item.quantity
        total_inr += line_total
        lines.append(
            CartLineOut(
                dish_id=item.dish_id,
                name=item.dish.name,
                quantity=item.quantity,
                unit_price_inr=item.dish.price_inr,
                line_total_inr=line_total,
            )
        )
        if not dish_effective_allergens(item.dish):
            has_empty_allergens = True
        if profile.diet == "jain" and item.dish.jain_friendly:
            has_jain_unverified = True

    warnings: list[str] = []
    if has_empty_allergens and profile.allergens:
        warnings.append("Some dishes list no allergens in the dataset; ask the restaurant to confirm.")
    if has_jain_unverified:
        warnings.append("Jain-friendly flags are dataset-provided and unverified against kitchen ingredients.")
    if profile.budget_inr is not None and total_inr > profile.budget_inr:
        warnings.append(f"Cart total ₹{total_inr} exceeds profile budget ₹{profile.budget_inr}.")

    return CartOut(
        restaurant_id=cart.restaurant_id,
        lines=lines,
        total_inr=total_inr,
        version=cart.version,
        warnings=warnings,
    )


def _invalidate_open_confirmations(session: Session, user_id: str) -> None:
    now = datetime.now(timezone.utc)
    open_confs = session.scalars(
        select(Confirmation).where(
            Confirmation.user_id == user_id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
    ).all()
    for c in open_confs:
        c.superseded_at = now


def view_cart(session: Session, user: User) -> CartOut:
    profile = _get_or_create_profile(session, user)
    cart = _get_or_create_cart(session, user.id)
    return _build_cart_out(cart, profile)


def update_cart_item(session: Session, user: User, req: CartItemRequest) -> CartOut:
    profile = _get_or_create_profile(session, user)
    cart = _get_or_create_cart(session, user.id)

    dish = session.scalar(
        select(Dish)
        .options(selectinload(Dish.allergen_rows), selectinload(Dish.restaurant))
        .where(Dish.id == req.dish_id)
    )
    if dish is None:
        raise CommerceError(
            "NOT_FOUND",
            f"Dish '{req.dish_id}' not found.",
            status_code=404,
            suggestions=["Look up dishes via search or get_menu first."],
        )

    existing_item = next((i for i in cart.items if i.dish_id == req.dish_id), None)

    if req.mode == "set" and req.quantity == 0:
        if existing_item is not None:
            session.delete(existing_item)
            cart.items = [i for i in cart.items if i.dish_id != req.dish_id]
            if not cart.items:
                cart.restaurant_id = None
            cart.version += 1
            _invalidate_open_confirmations(session, user.id)
            session.commit()
        return _build_cart_out(cart, profile)

    if req.quantity < 1 or req.quantity > 20:
        raise CommerceError(
            "QUANTITY_LIMIT",
            "Quantity must be between 1 and 20 (or 0 with mode='set' to remove).",
            status_code=400,
            suggestions=["Provide a quantity from 1 to 20."],
        )

    enforce_dish_for_profile(dish, dish.restaurant, profile)

    old_item: CartItem | None = None
    if req.replaces_dish_id:
        old_item = next((i for i in cart.items if i.dish_id == req.replaces_dish_id), None)
        if old_item is None:
            raise CommerceError(
                "NOT_FOUND",
                f"Dish '{req.replaces_dish_id}' to replace is not in the cart.",
                status_code=404,
                suggestions=["Check GET /api/cart for current cart items."],
            )

    if cart.restaurant_id is not None and cart.restaurant_id != dish.restaurant_id:
        if not req.replace_cart and cart.items:
            raise CommerceError(
                "CART_CONFLICT",
                f"Cart already contains items from restaurant {cart.restaurant_id}.",
                status_code=409,
                suggestions=["Pass replace_cart=true to start a new cart at this restaurant."],
            )
        for item in list(cart.items):
            session.delete(item)
        cart.items = []
        cart.restaurant_id = None
        existing_item = None
        old_item = None

    if old_item is not None:
        session.delete(old_item)
        cart.items = [i for i in cart.items if i.dish_id != req.replaces_dish_id]
        if req.dish_id == req.replaces_dish_id:
            existing_item = None

    new_qty = req.quantity if (req.mode == "set" or existing_item is None) else existing_item.quantity + req.quantity
    if new_qty > 20:
        raise CommerceError(
            "QUANTITY_LIMIT",
            f"Combined quantity {new_qty} exceeds the maximum of 20 per dish.",
            status_code=400,
            suggestions=["Set quantity to 20 or less."],
        )

    cart.restaurant_id = dish.restaurant_id
    if existing_item is not None:
        existing_item.quantity = new_qty
    else:
        ci = CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty)
        session.add(ci)
        cart.items.append(ci)

    cart.version += 1
    _invalidate_open_confirmations(session, user.id)
    session.commit()
    session.refresh(cart)
    return _build_cart_out(cart, profile)


def remove_cart_item(session: Session, user: User, dish_id: str) -> CartOut:
    return update_cart_item(
        session,
        user,
        CartItemRequest(dish_id=dish_id, quantity=0, mode="set"),
    )


def _effective_budget(profile_budget: int | None, max_total_inr: int | None) -> int | None:
    limits = [b for b in (profile_budget, max_total_inr) if b is not None]
    return min(limits) if limits else None


def _validate_cart_for_checkout(
    session: Session, cart: Cart, profile: Profile, max_total_inr: int | None
) -> tuple[Restaurant, int, int, int, int | None]:
    if not cart.items or cart.restaurant_id is None:
        raise CommerceError(
            "CART_EMPTY",
            "Cannot preview or place an order with an empty cart.",
            status_code=400,
            suggestions=["Add at least one compliant dish to the cart first."],
        )
    rest = session.get(Restaurant, cart.restaurant_id)
    if rest is None:
        raise CommerceError("NOT_FOUND", "Cart restaurant not found.", status_code=404)

    for item in cart.items:
        enforce_dish_for_profile(item.dish, rest, profile)

    total_inr = sum(item.dish.price_inr * item.quantity for item in cart.items)

    effective_limit = _effective_budget(profile.budget_inr, max_total_inr)
    if effective_limit is not None and total_inr > effective_limit:
        raise CommerceError(
            "BUDGET_EXCEEDED",
            f"Cart total ₹{total_inr} exceeds your budget limit of ₹{effective_limit}.",
            status_code=400,
            suggestions=["Remove items or reduce quantities to stay within budget."],
        )

    max_prep = max(item.dish.prep_minutes for item in cart.items)
    eta = compute_eta_minutes(max_prep, profile.lat, profile.lng, rest.lat, rest.lng)
    return rest, total_inr, max_prep, eta, effective_limit


def _snapshot_for_cart(cart_out: CartOut, address: str) -> tuple[dict, str]:
    snapshot = {
        "restaurant_id": cart_out.restaurant_id,
        "lines": [line.model_dump() for line in cart_out.lines],
        "total_inr": cart_out.total_inr,
        "address": address,
    }
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return snapshot, hashlib.sha256(encoded).hexdigest()


def preview_order(
    session: Session, user: User, *, max_total_inr: int | None = None
) -> PreviewOrderResponse:
    profile = _get_or_create_profile(session, user)
    cart = _get_or_create_cart(session, user.id)
    _rest, total_inr, _max_prep, eta, effective_limit = _validate_cart_for_checkout(
        session, cart, profile, max_total_inr
    )
    cart_out = _build_cart_out(cart, profile)
    snapshot, snap_hash = _snapshot_for_cart(cart_out, profile.address_text)

    _invalidate_open_confirmations(session, user.id)
    raw_conf = secrets.token_urlsafe(24)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    session.add(
        Confirmation(
            id_hash=hash_token(raw_conf),
            user_id=user.id,
            cart_id=cart.id,
            cart_version=cart.version,
            snapshot=snapshot,
            snapshot_hash=snap_hash,
            total_inr=total_inr,
            effective_budget_inr=effective_limit,
            stage=1,
            expires_at=expires_at,
        )
    )
    session.commit()
    return PreviewOrderResponse(
        confirmation_id=raw_conf,
        expires_at=expires_at,
        cart=cart_out,
        address=profile.address_text,
        eta_minutes=eta,
        needs_second_confirmation=total_inr > 2000,
    )


def place_order(session: Session, user: User, confirmation_id: str) -> PlaceOrderResponse:
    profile = _get_or_create_profile(session, user)
    conf_hash = hash_token(confirmation_id)
    conf = session.scalar(
        select(Confirmation).where(
            Confirmation.id_hash == conf_hash,
            Confirmation.user_id == user.id,
        )
    )
    if conf is None:
        raise CommerceError(
            "CONFIRMATION_INVALID",
            "Confirmation token is invalid or does not belong to this user.",
            status_code=400,
            suggestions=["Call preview_order to obtain a valid confirmation_id."],
        )
    if conf.used_at is not None:
        raise CommerceError(
            "CONFIRMATION_USED",
            "This confirmation has already been used.",
            status_code=400,
            suggestions=["Inspect the existing order or create a new preview."],
            extra={"order_id": conf.order_id} if conf.order_id else None,
        )
    if conf.superseded_at is not None:
        raise CommerceError(
            "CONFIRMATION_STALE",
            "Cart or preview changed after this confirmation was created.",
            status_code=400,
            suggestions=["Call preview_order again to confirm the current cart."],
        )
    now = datetime.now(timezone.utc)
    if _as_utc(conf.expires_at) <= now:
        raise CommerceError(
            "CONFIRMATION_EXPIRED",
            "Confirmation expired (10-minute lifetime).",
            status_code=400,
            suggestions=["Call preview_order again for a fresh confirmation_id."],
        )

    cart = _get_or_create_cart(session, user.id)
    if cart.id != conf.cart_id or cart.version != conf.cart_version:
        raise CommerceError(
            "CONFIRMATION_STALE",
            "Cart changed after preview.",
            status_code=400,
            suggestions=["Call preview_order again."],
        )

    rest, total_inr, max_prep, eta, _limit = _validate_cart_for_checkout(
        session, cart, profile, conf.effective_budget_inr
    )
    cart_out = _build_cart_out(cart, profile)
    _snap, snap_hash = _snapshot_for_cart(cart_out, profile.address_text)
    if snap_hash != conf.snapshot_hash:
        raise CommerceError(
            "CONFIRMATION_STALE",
            "Order items, prices, or delivery address changed since preview.",
            status_code=400,
            suggestions=["Call preview_order again before placing the order."],
        )

    # Atomic single-use confirmation claim (G-06)
    claim_res = session.execute(
        update(Confirmation)
        .where(
            Confirmation.id_hash == conf_hash,
            Confirmation.user_id == user.id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
            Confirmation.expires_at > now,
        )
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    if claim_res.rowcount != 1:
        session.rollback()
        raise CommerceError(
            "CONFIRMATION_USED",
            "This confirmation has already been consumed or superseded.",
            status_code=400,
            suggestions=["Inspect your orders or create a new preview."],
        )

    if total_inr > 2000 and conf.stage == 1:
        stage2_raw = secrets.token_urlsafe(24)
        session.add(
            Confirmation(
                id_hash=hash_token(stage2_raw),
                user_id=user.id,
                cart_id=cart.id,
                cart_version=cart.version,
                snapshot=conf.snapshot,
                snapshot_hash=conf.snapshot_hash,
                total_inr=total_inr,
                effective_budget_inr=conf.effective_budget_inr,
                stage=2,
                expires_at=conf.expires_at,
            )
        )
        session.commit()
        raise CommerceError(
            "HIGH_VALUE_CONFIRMATION_REQUIRED",
            f"Order total ₹{total_inr} exceeds ₹2,000 and requires a second explicit confirmation.",
            status_code=409,
            suggestions=["Ask the user to confirm once more, then place with the stage-2 confirmation_id."],
            extra={"confirmation_id": stage2_raw},
        )

    # Conditional cart version lock (G-05 / G-06)
    cart_lock = session.execute(
        update(Cart)
        .where(Cart.id == cart.id, Cart.version == conf.cart_version)
        .values(version=cart.version + 1, restaurant_id=None)
        .execution_options(synchronize_session=False)
    )
    if cart_lock.rowcount != 1:
        session.rollback()
        raise CommerceError(
            "CONFIRMATION_STALE",
            "Cart was modified concurrently during order placement.",
            status_code=400,
            suggestions=["Call preview_order again."],
        )

    order_id = f"ORD-{uuid.uuid4().hex[:12]}"
    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=rest.id,
        status="PLACED",
        total_inr=total_inr,
        address_snapshot=profile.address_text,
        prep_minutes=max_prep,
        eta_minutes=eta,
        placed_at=now,
        confirmation_hash=conf_hash,
    )
    session.add(order)
    for item in cart.items:
        session.add(
            OrderItem(
                order_id=order_id,
                dish_id=item.dish_id,
                name=item.dish.name,
                unit_price_inr=item.dish.price_inr,
                quantity=item.quantity,
            )
        )
    session.add(
        OrderEvent(
            id=f"EVT-{uuid.uuid4().hex[:12]}",
            order_id=order_id,
            status="PLACED",
            at=now,
        )
    )
    session.execute(
        update(Confirmation)
        .where(Confirmation.id_hash == conf_hash)
        .values(order_id=order_id)
        .execution_options(synchronize_session=False)
    )

    for item in list(cart.items):
        session.delete(item)
    cart.items = []
    session.commit()
    return PlaceOrderResponse(
        order_id=order_id,
        status="PLACED",
        total_inr=total_inr,
        eta_minutes=eta,
    )


_FORWARD_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


def _sim_speed(override: float | None = None) -> float:
    if override is not None:
        return max(0.01, float(override))
    try:
        return max(0.01, float(os.environ.get("SIM_SPEED", "1.0")))
    except ValueError:
        return 1.0


def advance_order_state(
    session: Session,
    order: Order,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> bool:
    """Advance order forward based on elapsed simulated time using compare-and-set."""
    if order.status in ("DELIVERED", "CANCELLED"):
        return False

    now_utc = _as_utc(now or datetime.now(timezone.utc))
    placed_utc = _as_utc(order.placed_at)
    speed = _sim_speed(sim_speed)
    elapsed_sec = max(0.0, (now_utc - placed_utc).total_seconds()) * speed

    prep_sec = max(120.0, float(order.prep_minutes) * 60.0)
    delivered_sec = max(prep_sec, float(order.eta_minutes) * 60.0)
    thresholds = (
        ("PLACED", 0.0),
        ("ACCEPTED", 60.0),
        ("PREPARING", 120.0),
        ("OUT_FOR_DELIVERY", prep_sec),
        ("DELIVERED", delivered_sec),
    )

    cur_idx = _FORWARD_STATUSES.index(order.status)
    existing_statuses = {ev.status for ev in order.events}
    changed = False

    for idx in range(cur_idx + 1, len(thresholds)):
        target_status, threshold_sec = thresholds[idx]
        if elapsed_sec < threshold_sec:
            break
        cas = session.execute(
            update(Order)
            .where(Order.id == order.id, Order.status == _FORWARD_STATUSES[idx - 1])
            .values(status=target_status)
            .execution_options(synchronize_session=False)
        )
        if cas.rowcount == 1:
            order.status = target_status
            event_at = placed_utc + timedelta(seconds=threshold_sec / speed)
            if target_status not in existing_statuses:
                ev = OrderEvent(
                    id=f"EVT-{uuid.uuid4().hex[:12]}",
                    order_id=order.id,
                    status=target_status,
                    at=event_at,
                )
                session.add(ev)
                order.events.append(ev)
                existing_statuses.add(target_status)
            changed = True
    return changed


def list_orders(session: Session, user: User) -> OrderListResponse:
    orders = session.scalars(
        select(Order)
        .options(selectinload(Order.events))
        .where(Order.user_id == user.id)
        .order_by(Order.placed_at.desc())
    ).all()
    dirty = False
    for o in orders:
        if advance_order_state(session, o):
            dirty = True
    if dirty:
        session.commit()
    return OrderListResponse(
        orders=[
            OrderSummaryOut(
                order_id=o.id,
                restaurant_id=o.restaurant_id,
                status=o.status,  # type: ignore[arg-type]
                total_inr=o.total_inr,
                eta_minutes=o.eta_minutes,
                placed_at=_as_utc(o.placed_at),
            )
            for o in orders
        ]
    )


def get_order(
    session: Session,
    user: User,
    order_id: str,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> OrderDetailResponse:
    order = session.scalar(
        select(Order)
        .options(selectinload(Order.items), selectinload(Order.events))
        .where(Order.id == order_id, Order.user_id == user.id)
    )
    if order is None:
        raise CommerceError(
            "NOT_FOUND",
            f"Order '{order_id}' not found.",
            status_code=404,
            suggestions=["List your orders via GET /api/orders."],
        )
    if advance_order_state(session, order, now=now, sim_speed=sim_speed):
        session.commit()
    return OrderDetailResponse(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        status=order.status,  # type: ignore[arg-type]
        total_inr=order.total_inr,
        address_snapshot=order.address_snapshot,
        eta_minutes=order.eta_minutes,
        placed_at=_as_utc(order.placed_at),
        items=[
            OrderItemOut(
                dish_id=it.dish_id,
                name=it.name,
                unit_price_inr=it.unit_price_inr,
                quantity=it.quantity,
            )
            for it in order.items
        ],
        history=[
            OrderEventOut(status=ev.status, at=_as_utc(ev.at))  # type: ignore[arg-type]
            for ev in sorted(order.events, key=lambda e: _as_utc(e.at))
        ],
    )


def track_order(
    session: Session,
    user: User,
    order_id: str | None = None,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> TrackOrderResponse:
    stmt = (
        select(Order)
        .options(selectinload(Order.events))
        .where(Order.user_id == user.id)
    )
    if order_id is None:
        stmt = stmt.order_by(Order.placed_at.desc()).limit(1)
    else:
        stmt = stmt.where(Order.id == order_id)
    order = session.scalar(stmt)
    if order is None:
        raise CommerceError(
            "NOT_FOUND",
            "Order not found." if order_id is None else f"Order '{order_id}' not found.",
            status_code=404,
            suggestions=["Place an order first or pass a valid order_id."],
        )
    if advance_order_state(session, order, now=now, sim_speed=sim_speed):
        session.commit()
    return TrackOrderResponse(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        status=order.status,  # type: ignore[arg-type]
        eta_minutes=order.eta_minutes,
        history=[
            OrderEventOut(status=ev.status, at=_as_utc(ev.at))  # type: ignore[arg-type]
            for ev in sorted(order.events, key=lambda e: _as_utc(e.at))
        ],
        can_cancel=order.status in ("PLACED", "ACCEPTED"),
    )


def cancel_order(
    session: Session,
    user: User,
    order_id: str,
    *,
    now: datetime | None = None,
    sim_speed: float | None = None,
) -> CancelOrderResponse:
    order = session.scalar(
        select(Order)
        .options(selectinload(Order.events))
        .where(Order.id == order_id, Order.user_id == user.id)
    )
    if order is None:
        raise CommerceError(
            "NOT_FOUND",
            f"Order '{order_id}' not found.",
            status_code=404,
            suggestions=["List your orders via GET /api/orders."],
        )
    if order.status == "CANCELLED":
        assert order.cancelled_at is not None
        return CancelOrderResponse(
            order_id=order.id,
            status="CANCELLED",
            cancelled_at=_as_utc(order.cancelled_at),
        )

    if advance_order_state(session, order, now=now, sim_speed=sim_speed):
        session.commit()

    if order.status not in ("PLACED", "ACCEPTED"):
        raise CommerceError(
            "ORDER_NOT_CANCELLABLE",
            f"Order '{order_id}' is already {order.status} and can no longer be cancelled.",
            status_code=409,
            suggestions=["Orders can only be cancelled while PLACED or ACCEPTED."],
        )

    now_utc = _as_utc(now or datetime.now(timezone.utc))
    cas = session.execute(
        update(Order)
        .where(Order.id == order.id, Order.status.in_(("PLACED", "ACCEPTED")))
        .values(status="CANCELLED", cancelled_at=now_utc)
        .execution_options(synchronize_session=False)
    )
    if cas.rowcount != 1:
        session.refresh(order)
        if order.status == "CANCELLED" and order.cancelled_at is not None:
            return CancelOrderResponse(
                order_id=order.id,
                status="CANCELLED",
                cancelled_at=_as_utc(order.cancelled_at),
            )
        raise CommerceError(
            "ORDER_NOT_CANCELLABLE",
            f"Order '{order_id}' transitioned to {order.status} and cannot be cancelled.",
            status_code=409,
            suggestions=["Check order status with track_order."],
        )

    order.status = "CANCELLED"
    order.cancelled_at = now_utc
    session.add(
        OrderEvent(
            id=f"EVT-{uuid.uuid4().hex[:12]}",
            order_id=order.id,
            status="CANCELLED",
            at=now_utc,
        )
    )
    session.commit()
    return CancelOrderResponse(
        order_id=order.id,
        status="CANCELLED",
        cancelled_at=now_utc,
    )
