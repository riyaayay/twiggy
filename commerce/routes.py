from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from commerce import service
from commerce.auth import make_current_user_dep
from commerce.models import User
from commerce.schemas import (
    AuthResponse,
    CancelOrderResponse,
    CartItemRequest,
    CartOut,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    MenuResponse,
    OrderDetailResponse,
    OrderListResponse,
    PlaceOrderRequest,
    PlaceOrderResponse,
    PreviewOrderRequest,
    PreviewOrderResponse,
    ProfileResponse,
    ProfileUpdateRequest,
    SearchResponse,
    SignupRequest,
    TrackOrderResponse,
)


def build_router(get_db) -> APIRouter:
    router = APIRouter(prefix="/api")
    get_current_user = make_current_user_dep(get_db)

    @router.post("/auth/signup", response_model=AuthResponse, status_code=201)
    def signup(req: SignupRequest, session: Session = Depends(get_db)) -> AuthResponse:
        return service.signup_user(session, req)

    @router.post("/auth/login", response_model=AuthResponse)
    def login(req: LoginRequest, session: Session = Depends(get_db)) -> AuthResponse:
        return service.login_user(session, req)

    @router.post("/eval/token", response_model=EvalTokenResponse)
    def eval_token(req: EvalTokenRequest, session: Session = Depends(get_db)) -> EvalTokenResponse:
        return service.create_eval_user_token(session, req)

    @router.get("/profile", response_model=ProfileResponse)
    def read_profile(
        user: User = Depends(get_current_user), session: Session = Depends(get_db)
    ) -> ProfileResponse:
        return service.get_profile(session, user)

    @router.put("/profile", response_model=ProfileResponse)
    def write_profile(
        req: ProfileUpdateRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> ProfileResponse:
        return service.update_profile(session, user, req)

    @router.get("/restaurants/search", response_model=SearchResponse)
    def search_restaurants(
        query: str | None = Query(default=None),
        cuisine: str | None = Query(default=None),
        veg_only: bool = Query(default=False),
        max_price_inr: int | None = Query(default=None, ge=1),
        min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
        max_eta_minutes: int | None = Query(default=None, ge=1),
        max_spice: int | None = Query(default=None, ge=0, le=5),
        limit: int = Query(default=10, ge=1, le=50),
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> SearchResponse:
        return service.search_restaurants(
            session,
            user,
            query=query,
            cuisine=cuisine,
            veg_only=veg_only,
            max_price_inr=max_price_inr,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            max_spice=max_spice,
            limit=limit,
        )

    @router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
    def read_menu(
        restaurant_id: str,
        query: str | None = Query(default=None),
        max_price_inr: int | None = Query(default=None, ge=1),
        max_spice: int | None = Query(default=None, ge=0, le=5),
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> MenuResponse:
        return service.get_menu(
            session,
            user,
            restaurant_id,
            query=query,
            max_price_inr=max_price_inr,
            max_spice=max_spice,
        )

    @router.get("/cart", response_model=CartOut)
    def read_cart(
        user: User = Depends(get_current_user), session: Session = Depends(get_db)
    ) -> CartOut:
        return service.view_cart(session, user)

    @router.post("/cart/items", response_model=CartOut)
    def upsert_cart_item(
        req: CartItemRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return service.update_cart_item(session, user, req)

    @router.delete("/cart/items/{dish_id}", response_model=CartOut)
    def delete_cart_item(
        dish_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return service.remove_cart_item(session, user, dish_id)

    @router.post("/orders/preview", response_model=PreviewOrderResponse)
    def preview(
        req: PreviewOrderRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> PreviewOrderResponse:
        return service.preview_order(session, user, max_total_inr=req.max_total_inr)

    @router.post("/orders", response_model=PlaceOrderResponse, status_code=201)
    def place(
        req: PlaceOrderRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> PlaceOrderResponse:
        return service.place_order(session, user, req.confirmation_id)

    @router.get("/orders", response_model=OrderListResponse)
    def list_user_orders(
        user: User = Depends(get_current_user), session: Session = Depends(get_db)
    ) -> OrderListResponse:
        return service.list_orders(session, user)

    @router.get("/orders/latest/track", response_model=TrackOrderResponse)
    def track_latest_order(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> TrackOrderResponse:
        return service.track_order(session, user, None)

    @router.get("/orders/{order_id}/track", response_model=TrackOrderResponse)
    def track_specific_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> TrackOrderResponse:
        return service.track_order(session, user, order_id)

    @router.post("/orders/{order_id}/cancel", response_model=CancelOrderResponse)
    def cancel_specific_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CancelOrderResponse:
        return service.cancel_order(session, user, order_id)

    @router.get("/orders/{order_id}", response_model=OrderDetailResponse)
    def read_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> OrderDetailResponse:
        return service.get_order(session, user, order_id)

    return router
