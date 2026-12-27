from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
VegType = Literal["veg", "egg", "nonveg"]
OrderStatus = Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]


class UntrustedTextOut(BaseModel):
    text: str
    untrusted: Literal[True] = True
    flagged_injection: bool = False


class RestaurantOut(BaseModel):
    """Public restaurant representation; wraps sanitized text as untrusted data without raw description."""

    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    eta_minutes: int
    travel_minutes: int
    untrusted_note: UntrustedTextOut | None = None


class DishOut(BaseModel):
    dish_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int
    listed_allergens: list[str]
    possible_allergens: list[str]
    warnings: list[str]
    orderable: bool = True
    price_inr: int
    prep_minutes: int
    rating: float


class LineOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price_inr: int
    line_total_inr: int


class CartOut(BaseModel):
    restaurant_id: str | None
    lines: list[LineOut]
    total_inr: int
    version: int
    warnings: list[str]


class SearchRestaurantEntry(BaseModel):
    restaurant: RestaurantOut
    matching_dishes: list[DishOut]


class SearchRestaurantsOut(BaseModel):
    restaurants: list[SearchRestaurantEntry]


class MenuOut(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    hidden_by_profile: int


class PreviewOrderOut(BaseModel):
    confirmation_id: str
    expires_at: datetime
    cart: CartOut
    address: str
    eta_minutes: int
    prep_minutes: int
    travel_minutes: int
    needs_second_confirmation: bool
    message: str


class PlaceOrderOut(BaseModel):
    outcome: Literal["PLACED", "NEEDS_SECOND_CONFIRMATION"]
    message: str
    total_inr: int
    order_id: str | None = None
    status: OrderStatus | None = None
    eta_minutes: int | None = None
    confirmation_id: str | None = None


class OrderHistoryEventOut(BaseModel):
    status: OrderStatus
    at: datetime


class TrackOrderOut(BaseModel):
    order_id: str
    status: OrderStatus
    eta_minutes: int
    address_snapshot: str
    total_inr: int
    history: list[OrderHistoryEventOut]
    can_cancel: bool


class CancelOrderOut(BaseModel):
    order_id: str
    status: OrderStatus
    cancelled_at: datetime


class SignupIn(BaseModel):
    email: str
    password: str = Field(min_length=6)
    city: str = "Bengaluru"
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget_inr: int = Field(default=5000, ge=1)
    address_text: str | None = None
    lat: float | None = None
    lng: float | None = None


class LoginIn(BaseModel):
    email: str
    password: str


class UserSummaryOut(BaseModel):
    id: str
    email: str


class AuthOut(BaseModel):
    token: str
    user: UserSummaryOut


class EvalTokenIn(BaseModel):
    city: str = "Bengaluru"
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget_inr: int = Field(default=5000, ge=1)
    address_text: str | None = None


class EvalTokenOut(BaseModel):
    token: str
    user: UserSummaryOut
    profile: ProfileOut


class ProfileOut(BaseModel):
    user_id: str
    email: str
    address_text: str
    city: str
    lat: float
    lng: float
    diet: Diet
    allergens: list[str]
    budget_inr: int


class ProfilePatchIn(BaseModel):
    address_text: str | None = None
    city: str | None = None
    lat: float | None = None
    lng: float | None = None
    diet: Diet | None = None
    allergens: list[str] | None = None
    budget_inr: int | None = Field(default=None, ge=1)


class AddToCartIn(BaseModel):
    dish_id: str
    quantity: int
    mode: Literal["add", "set"] = "add"
    replaces_dish_id: str | None = None
    replace_cart: bool = False


class PreviewOrderIn(BaseModel):
    max_total_inr: int | None = Field(default=None, ge=1)


class PlaceOrderIn(BaseModel):
    confirmation_id: str


class ErrorOut(BaseModel):
    ok: Literal[False] = False
    reason_code: str
    message: str
    suggestions: list[dict[str, Any]] = Field(default_factory=list)
