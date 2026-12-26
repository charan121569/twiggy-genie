from contextvars import ContextVar
from typing import Optional

from fastapi import HTTPException
from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from app.auth import get_user_from_token
from app.commerce import (
    get_order_history_service,
    get_order_status_service,
    get_restaurant_menu_service,
    place_order_service,
    preview_order_service,
    search_dishes_service,
    search_restaurants_service,
)
from app.database import SessionLocal
from app.models import User
from app.schemas import (
    CartItemIn,
    DishOut,
    OrderOut,
    PlaceOrderRequest,
    PreviewOrderRequest,
    PreviewOrderResponse,
    RestaurantOut,
    UserProfileOut,
)

# Per-request Bearer token propagated by ASGI middleware on /mcp
mcp_bearer_token_var: ContextVar[Optional[str]] = ContextVar("mcp_bearer_token", default=None)

mcp_server = MCPServer(
    name="genie-food-mcp",
    instructions=(
        "Genie Food Ordering MCP Server. Always check user profile/allergies, "
        "preview orders with preview_order to obtain a confirmation_id, and never "
        "place an order without explicit user confirmation (and high-value confirmation above ₹2,000)."
    ),
)


def _resolve_authenticated_user(db, ctx: Optional[Context] = None) -> User:
    token = mcp_bearer_token_var.get()
    if not token and ctx is not None:
        try:
            auth_header = (ctx.headers or {}).get("authorization") or (ctx.headers or {}).get("Authorization")
            if auth_header and auth_header.lower().startswith("bearer "):
                token = auth_header.split(" ", 1)[1].strip()
        except Exception:
            token = None

    if not token:
        raise ValueError("UNAUTHORIZED: Missing Bearer token for MCP request.")
    try:
        return get_user_from_token(token, db)
    except HTTPException as exc:
        raise ValueError(f"UNAUTHORIZED: {exc.detail}") from exc


class RestaurantSearchResult(BaseModel):
    restaurants: list[RestaurantOut]
    count: int


class DishSearchResult(BaseModel):
    dishes: list[DishOut]
    count: int


class RestaurantMenuResult(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    count: int


class OrderHistoryResult(BaseModel):
    orders: list[OrderOut]
    count: int


@mcp_server.tool()
def search_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    is_open: Optional[bool] = None,
    max_delivery_eta_mins: Optional[int] = None,
    min_rating: Optional[float] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    limit: int = Field(default=15, ge=1, le=50),
    ctx: Context = None,  # type: ignore[assignment]
) -> RestaurantSearchResult:
    """Search and filter restaurants by city, cuisine, name query, open status, ETA, rating, veg, or Jain support."""
    db = SessionLocal()
    try:
        _resolve_authenticated_user(db, ctx)
        restaurants = search_restaurants_service(
            db=db,
            city=city,
            cuisine=cuisine,
            query=query,
            is_open=is_open,
            max_delivery_eta_mins=max_delivery_eta_mins,
            min_rating=min_rating,
            veg_only=veg_only,
            jain_only=jain_only,
            limit=limit,
        )
        return RestaurantSearchResult(restaurants=restaurants, count=len(restaurants))
    finally:
        db.close()


@mcp_server.tool()
def search_dishes(
    query: Optional[str] = None,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    max_price_inr: Optional[float] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    spice_level: Optional[str] = None,
    max_delivery_eta_mins: Optional[int] = None,
    open_only: bool = True,
    safe_only: bool = True,
    all_cities: bool = False,
    limit: int = Field(default=20, ge=1, le=100),
    ctx: Context = None,  # type: ignore[assignment]
) -> DishSearchResult:
    """Search dishes across restaurants, automatically evaluating dietary, Jain, and allergen safety for the authenticated user."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        dishes = search_dishes_service(
            db=db,
            user=user,
            query=query,
            city=None if all_cities else (city or user.city),
            cuisine=cuisine,
            max_price_inr=max_price_inr,
            veg_only=veg_only,
            jain_only=jain_only,
            spice_level=spice_level,
            max_delivery_eta_mins=max_delivery_eta_mins,
            open_only=open_only,
            safe_only=safe_only,
            limit=limit,
        )
        return DishSearchResult(dishes=dishes, count=len(dishes))
    finally:
        db.close()


@mcp_server.tool()
def get_restaurant_menu(
    restaurant_id: str,
    query: Optional[str] = None,
    category: Optional[str] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    max_price_inr: Optional[float] = None,
    spice_level: Optional[str] = None,
    safe_only: bool = False,
    ctx: Context = None,  # type: ignore[assignment]
) -> RestaurantMenuResult:
    """Retrieve a restaurant's menu with per-dish safety status evaluated against the authenticated user's profile."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        try:
            restaurant, dishes = get_restaurant_menu_service(
                db=db,
                restaurant_id=restaurant_id,
                user=user,
                query=query,
                category=category,
                veg_only=veg_only,
                jain_only=jain_only,
                max_price_inr=max_price_inr,
                spice_level=spice_level,
                safe_only=safe_only,
            )
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
        return RestaurantMenuResult(restaurant=restaurant, dishes=dishes, count=len(dishes))
    finally:
        db.close()


@mcp_server.tool()
def get_user_profile(ctx: Context = None) -> UserProfileOut:  # type: ignore[assignment]
    """Get the authenticated user's profile, city, dietary preference, Jain setting, allergies, and default budget."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        return UserProfileOut(
            id=user.id,
            email=user.email,
            name=user.name,
            city=user.city,
            dietary_preference=user.dietary_preference,
            jain_friendly=user.jain_friendly,
            allergies=user.allergies or [],
            default_budget_inr=user.default_budget_inr,
            saved_address=user.saved_address,
        )
    finally:
        db.close()


@mcp_server.tool()
def preview_order(
    restaurant_id: str,
    items: list[CartItemIn],
    delivery_city: Optional[str] = None,
    delivery_address: Optional[str] = None,
    max_budget_inr: Optional[float] = None,
    max_delivery_eta_mins: Optional[int] = None,
    ctx: Context = None,  # type: ignore[assignment]
) -> PreviewOrderResponse:
    """Validate cart against all dietary, Jain, allergen, closed-restaurant, city, ETA, and budget guardrails, and generate a single-use confirmation_id."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        req = PreviewOrderRequest(
            restaurant_id=restaurant_id,
            items=items,
            delivery_city=delivery_city,
            delivery_address=delivery_address,
            max_budget_inr=max_budget_inr,
            max_delivery_eta_mins=max_delivery_eta_mins,
        )
        try:
            return preview_order_service(db=db, user=user, req=req)
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
    finally:
        db.close()


@mcp_server.tool()
def place_order(
    confirmation_id: str,
    high_value_confirmed: bool = False,
    delivery_address: Optional[str] = None,
    ctx: Context = None,  # type: ignore[assignment]
) -> OrderOut:
    """Place an order using a valid, unexpired, single-use confirmation_id bound to the authenticated user."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        req = PlaceOrderRequest(
            confirmation_id=confirmation_id,
            high_value_confirmed=high_value_confirmed,
            delivery_address=delivery_address,
        )
        try:
            return place_order_service(db=db, user=user, req=req)
        except HTTPException as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                raise ValueError(f"{detail.get('code', 'ORDER_ERROR')}: {detail.get('message', '')}") from exc
            raise ValueError(str(detail)) from exc
    finally:
        db.close()


@mcp_server.tool()
def get_order_status(order_id: str, ctx: Context = None) -> OrderOut:  # type: ignore[assignment]
    """Get live status and timeline for an order belonging to the authenticated user."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        try:
            return get_order_status_service(db=db, user=user, order_id=order_id)
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
    finally:
        db.close()


@mcp_server.tool()
def get_order_history(
    restaurant_name: Optional[str] = None,
    limit: int = Field(default=10, ge=1, le=50),
    ctx: Context = None,  # type: ignore[assignment]
) -> OrderHistoryResult:
    """Retrieve the authenticated user's past orders (supports 'your usual' preference memory)."""
    db = SessionLocal()
    try:
        user = _resolve_authenticated_user(db, ctx)
        orders = get_order_history_service(
            db=db,
            user=user,
            restaurant_name=restaurant_name,
            limit=limit,
        )
        return OrderHistoryResult(orders=orders, count=len(orders))
    finally:
        db.close()
