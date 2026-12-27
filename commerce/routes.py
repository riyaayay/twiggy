from __future__ import annotations

import os

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from commerce import service
from commerce.auth import authenticate_bearer_token
from commerce.errors import ToolDomainError
from commerce.models import Dish, Restaurant, User
from commerce.schemas import (
    AddToCartIn,
    AuthOut,
    CancelOrderOut,
    CartOut,
    EvalTokenIn,
    EvalTokenOut,
    LoginIn,
    MenuOut,
    PlaceOrderIn,
    PlaceOrderOut,
    PreviewOrderIn,
    PreviewOrderOut,
    ProfileOut,
    ProfilePatchIn,
    SearchRestaurantsOut,
    SignupIn,
    TrackOrderOut,
)

router = APIRouter()


def get_db(request: Request):
    session_factory = request.app.state.session_factory
    if session_factory is None:
        ensure_fn = getattr(request.app.state, "ensure_db_ready", None)
        if ensure_fn is not None:
            session_factory = ensure_fn()
    with session_factory() as session:
        yield session


@router.get("/health")
def health_route() -> dict[str, object]:
    return {
        "ok": True,
        "status": "healthy",
        "db_configured": bool(os.getenv("DATABASE_URL")),
    }


@router.get("/health/db")
def health_db_route(request: Request) -> dict[str, object]:
    try:
        sf = request.app.state.session_factory
        if sf is None:
            ensure_fn = getattr(request.app.state, "ensure_db_ready", None)
            if ensure_fn is not None:
                sf = ensure_fn()
        with sf() as session:
            restaurants = session.scalar(select(func.count()).select_from(Restaurant)) or 0
            dishes = session.scalar(select(func.count()).select_from(Dish)) or 0
        return {"ok": True, "restaurants": restaurants, "dishes": dishes}
    except Exception as exc:
        return {"ok": False, "reason_code": "DB_CONNECTION_ERROR", "message": str(exc)}


def get_current_user(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ToolDomainError("UNAUTHORIZED", "Missing or invalid bearer token.", status_code=401)
    raw_token = authorization.split(" ", 1)[1].strip()
    user = authenticate_bearer_token(session, raw_token)
    if user is None:
        raise ToolDomainError("UNAUTHORIZED", "Invalid or expired bearer token.", status_code=401)
    return user


@router.post("/auth/signup", response_model=AuthOut, status_code=201)
def signup_route(body: SignupIn, session: Session = Depends(get_db)) -> AuthOut:
    return service.signup(session, body)


@router.post("/auth/login", response_model=AuthOut)
def login_route(body: LoginIn, session: Session = Depends(get_db)) -> AuthOut:
    return service.login(session, body)


@router.post("/api/eval/token", response_model=EvalTokenOut, status_code=201)
def eval_token_route(body: EvalTokenIn | None = None, session: Session = Depends(get_db)) -> EvalTokenOut:
    return service.create_eval_token(session, body or EvalTokenIn())


@router.get("/profile", response_model=ProfileOut)
def get_profile_route(user: User = Depends(get_current_user), session: Session = Depends(get_db)) -> ProfileOut:
    return service.get_profile(session, user.id)


@router.patch("/profile", response_model=ProfileOut)
def patch_profile_route(
    body: ProfilePatchIn,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> ProfileOut:
    return service.update_profile(session, user.id, body)


@router.get("/restaurants/search", response_model=SearchRestaurantsOut)
def search_restaurants_route(
    query: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    veg_only: bool = Query(default=False),
    max_price_inr: int | None = Query(default=None),
    min_rating: float | None = Query(default=None),
    max_eta_minutes: int | None = Query(default=None),
    min_spice: int | None = Query(default=None),
    max_spice: int | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> SearchRestaurantsOut:
    return service.search_restaurants(
        session,
        user.id,
        query=query,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price_inr=max_price_inr,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        min_spice=min_spice,
        max_spice=max_spice,
        limit=limit,
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut)
def get_menu_route(
    restaurant_id: str,
    query: str | None = Query(default=None),
    max_price_inr: int | None = Query(default=None),
    max_spice: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> MenuOut:
    return service.get_menu(
        session,
        user.id,
        restaurant_id,
        query=query,
        max_price_inr=max_price_inr,
        max_spice=max_spice,
    )


@router.get("/cart", response_model=CartOut)
def view_cart_route(user: User = Depends(get_current_user), session: Session = Depends(get_db)) -> CartOut:
    return service.view_cart(session, user.id)


@router.post("/cart/items", response_model=CartOut)
def add_to_cart_route(
    body: AddToCartIn,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> CartOut:
    return service.add_to_cart(session, user.id, body)


@router.post("/orders/preview", response_model=PreviewOrderOut)
def preview_order_route(
    body: PreviewOrderIn | None = None,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> PreviewOrderOut:
    max_total = body.max_total_inr if body else None
    return service.preview_order(session, user.id, max_total_inr=max_total)


@router.post("/orders", response_model=PlaceOrderOut)
def place_order_route(
    body: PlaceOrderIn,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> PlaceOrderOut:
    return service.place_order(session, user.id, body.confirmation_id)


@router.get("/orders/latest", response_model=TrackOrderOut)
def track_latest_order_route(
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> TrackOrderOut:
    return service.track_order(session, user.id, order_id=None)


@router.get("/orders/{order_id}", response_model=TrackOrderOut)
def track_order_route(
    order_id: str,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> TrackOrderOut:
    return service.track_order(session, user.id, order_id=order_id)


@router.post("/orders/{order_id}/cancel", response_model=CancelOrderOut)
def cancel_order_route(
    order_id: str,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_db),
) -> CancelOrderOut:
    return service.cancel_order(session, user.id, order_id=order_id)
