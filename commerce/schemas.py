from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
OrderStatus = Literal[
    "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
]


class SignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=6, max_length=255)
    address_text: str = Field(default="City Centre", min_length=1, max_length=500)
    city: City = "Bengaluru"
    lat: float | None = None
    lng: float | None = None
    diet: Diet = "veg"
    allergens: list[str] = Field(default_factory=list)
    budget_inr: int | None = Field(default=None, ge=1)


class LoginRequest(BaseModel):
    email: str
    password: str


class AuthResponse(BaseModel):
    user_id: str
    email: str
    token: str


class EvalTokenRequest(BaseModel):
    diet: Diet
    allergens: list[str] = Field(default_factory=list)
    city: City
    budget: int | None = Field(default=None, ge=1)


class EvalTokenResponse(BaseModel):
    token: str


class ProfileResponse(BaseModel):
    user_id: str
    email: str
    address_text: str
    city: City
    lat: float
    lng: float
    diet: Diet
    allergens: list[str]
    budget_inr: int | None


class ProfileUpdateRequest(BaseModel):
    address_text: str | None = Field(default=None, min_length=1, max_length=500)
    city: City | None = None
    lat: float | None = None
    lng: float | None = None
    diet: Diet | None = None
    allergens: list[str] | None = None
    budget_inr: int | None = Field(default=None, ge=1)


class RestaurantOut(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    eta_minutes: int


class DishOut(BaseModel):
    dish_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    listed_allergens: list[str]
    price_inr: int
    prep_minutes: int
    rating: float


class SearchEntryOut(BaseModel):
    restaurant: RestaurantOut
    matching_dishes: list[DishOut]


class SearchResponse(BaseModel):
    restaurants: list[SearchEntryOut]


class MenuResponse(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    hidden_by_profile: int


class CartItemRequest(BaseModel):
    dish_id: str
    quantity: int = Field(ge=0)
    mode: Literal["add", "set"] = "add"
    replaces_dish_id: str | None = None
    replace_cart: bool = False


class CartLineOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price_inr: int
    line_total_inr: int


class CartOut(BaseModel):
    restaurant_id: str | None
    lines: list[CartLineOut]
    total_inr: int
    version: int
    warnings: list[str]


class PreviewOrderRequest(BaseModel):
    max_total_inr: int | None = Field(default=None, ge=1)


class PreviewOrderResponse(BaseModel):
    confirmation_id: str
    expires_at: datetime
    cart: CartOut
    address: str
    eta_minutes: int
    needs_second_confirmation: bool


class PlaceOrderRequest(BaseModel):
    confirmation_id: str


class PlaceOrderResponse(BaseModel):
    order_id: str
    status: OrderStatus
    total_inr: int
    eta_minutes: int


class OrderItemOut(BaseModel):
    dish_id: str
    name: str
    unit_price_inr: int
    quantity: int


class OrderEventOut(BaseModel):
    status: OrderStatus
    at: datetime


class OrderSummaryOut(BaseModel):
    order_id: str
    restaurant_id: str
    status: OrderStatus
    total_inr: int
    eta_minutes: int
    placed_at: datetime


class OrderListResponse(BaseModel):
    orders: list[OrderSummaryOut]


class OrderDetailResponse(BaseModel):
    order_id: str
    restaurant_id: str
    status: OrderStatus
    total_inr: int
    address_snapshot: str
    eta_minutes: int
    placed_at: datetime
    items: list[OrderItemOut]
    history: list[OrderEventOut]


class TrackOrderResponse(BaseModel):
    order_id: str
    restaurant_id: str
    status: OrderStatus
    eta_minutes: int
    history: list[OrderEventOut]
    can_cancel: bool


class CancelOrderResponse(BaseModel):
    order_id: str
    status: OrderStatus
    cancelled_at: datetime
