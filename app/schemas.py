from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field


# --- Auth & User Profile ---

class RegisterRequest(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=6, max_length=128)
    city: str = Field(default="Bengaluru", min_length=2, max_length=80)
    dietary_preference: Literal["veg", "non_veg", "vegan", "eggetarian"] = "non_veg"
    jain_friendly: bool = False
    allergies: list[str] = Field(default_factory=list)
    default_budget_inr: Optional[float] = Field(default=None, gt=0)
    saved_address: str = Field(default="Indiranagar, Bengaluru", min_length=3, max_length=255)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TestTokenRequest(BaseModel):
    email: Optional[EmailStr] = None
    user_id: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    name: str


class UserProfileOut(BaseModel):
    id: str
    email: str
    name: str
    city: str
    dietary_preference: str
    jain_friendly: bool
    allergies: list[str]
    default_budget_inr: Optional[float] = None
    saved_address: str


class UpdateProfileRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    city: Optional[str] = Field(default=None, min_length=2, max_length=80)
    dietary_preference: Optional[Literal["veg", "non_veg", "vegan", "eggetarian"]] = None
    jain_friendly: Optional[bool] = None
    allergies: Optional[list[str]] = None
    default_budget_inr: Optional[float] = Field(default=None, gt=0)
    saved_address: Optional[str] = Field(default=None, min_length=3, max_length=255)


# --- Restaurants & Dishes ---

class RestaurantOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    delivery_eta_mins: int
    delivery_fee_inr: float
    is_open: bool
    is_pure_veg: bool
    supports_jain: bool
    address: str


class DishOut(BaseModel):
    id: str
    restaurant_id: str
    restaurant_name: Optional[str] = None
    restaurant_city: Optional[str] = None
    name: str
    description: str
    category: str
    price_inr: float
    is_veg: bool
    is_vegan: bool
    is_jain_friendly: bool
    spice_level: str
    allergens: Optional[list[str]] = None
    allergen_info_known: bool
    prep_time_mins: int
    is_available: bool
    popularity_score: float
    safety_status: str = "SAFE"
    safety_reasons: list[str] = Field(default_factory=list)


# --- Orders & Guardrails ---

class CartItemIn(BaseModel):
    dish_id: str
    quantity: int = Field(ge=1, le=50)


class PreviewOrderRequest(BaseModel):
    restaurant_id: str
    items: list[CartItemIn] = Field(min_length=1)
    delivery_city: Optional[str] = None
    delivery_address: Optional[str] = None
    max_budget_inr: Optional[float] = Field(default=None, gt=0)
    max_delivery_eta_mins: Optional[int] = Field(default=None, gt=0)


class PreviewLineItem(BaseModel):
    dish_id: str
    dish_name: str
    quantity: int
    unit_price_inr: float
    line_total_inr: float
    is_veg: bool
    is_jain_friendly: bool
    spice_level: str
    allergens: Optional[list[str]] = None


class GuardrailViolation(BaseModel):
    code: str
    message: str
    dish_id: Optional[str] = None
    dish_name: Optional[str] = None


class PreviewOrderResponse(BaseModel):
    valid: bool
    confirmation_id: Optional[str] = None
    expires_at: Optional[datetime] = None
    restaurant_id: str
    restaurant_name: str
    city: str
    items: list[PreviewLineItem] = Field(default_factory=list)
    subtotal_inr: float = 0.0
    delivery_fee_inr: float = 0.0
    tax_inr: float = 0.0
    total_inr: float = 0.0
    estimated_delivery_mins: int = 0
    requires_high_value_confirmation: bool = False
    high_value_threshold_inr: float = 2000.0
    violations: list[GuardrailViolation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    high_value_confirmed: bool = False
    delivery_address: Optional[str] = None


class OrderItemOut(BaseModel):
    dish_id: str
    dish_name: str
    quantity: int
    unit_price_inr: float
    line_total_inr: float


class OrderStatusEvent(BaseModel):
    status: str
    timestamp: str
    note: str


class OrderOut(BaseModel):
    id: str
    user_id: str
    restaurant_id: str
    restaurant_name: str
    confirmation_id: str
    status: str
    subtotal_inr: float
    delivery_fee_inr: float
    tax_inr: float
    total_inr: float
    estimated_delivery_mins: int
    delivery_address: str
    city: str
    items: list[OrderItemOut]
    status_history: list[OrderStatusEvent]
    created_at: datetime
    updated_at: datetime


# --- Group Cart (Bonus D) ---

class CreateGroupCartRequest(BaseModel):
    restaurant_id: str


class AddGroupCartItemRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)


class GroupCartItemOut(BaseModel):
    id: str
    dish_id: str
    dish_name: str
    unit_price_inr: float
    quantity: int
    added_by_user_id: str
    added_by_name: str


class GroupCartOut(BaseModel):
    id: str
    share_token: str
    owner_user_id: str
    restaurant_id: str
    restaurant_name: str
    status: str
    items: list[GroupCartItemOut]
    subtotal_inr: float


# --- Genie Chat ---

class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: Optional[str] = None


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    tool_calls: list[dict] = Field(default_factory=list)
    offered_dishes: list[DishOut] = Field(default_factory=list)
    cart_preview: Optional[PreviewOrderResponse] = None
    placed_order: Optional[OrderOut] = None
    needs_confirmation: bool = False
    needs_high_value_confirmation: bool = False
    clarifying_question: bool = False
