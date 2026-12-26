import re
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.config import get_settings
from app.guardrails import (
    calculate_eta_mins,
    compute_cart_hash,
    confirmation_expiry,
    evaluate_dish_safety,
    generate_confirmation_id,
    sanitize_untrusted_text,
)
from app.models import ConfirmationSnapshot, Dish, Order, OrderItem, Restaurant, User
from app.schemas import (
    DishOut,
    GuardrailViolation,
    OrderItemOut,
    OrderOut,
    OrderStatusEvent,
    PlaceOrderRequest,
    PreviewLineItem,
    PreviewOrderRequest,
    PreviewOrderResponse,
    RestaurantOut,
)

settings = get_settings()

ORDER_LIFECYCLE = ["CONFIRMED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

CITY_ALIASES = {
    "bangalore": "bengaluru",
    "blr": "bengaluru",
    "bombay": "mumbai",
    "madras": "chennai",
}

SPELLING_VARIANTS = {
    "biriyani": ["biriyani", "biryani"],
    "biryani": ["biryani", "biriyani"],
    "dosa": ["dosa", "dosai"],
    "dosai": ["dosai", "dosa"],
    "idli": ["idli", "idly"],
    "idly": ["idly", "idli"],
    "pulka": ["pulka", "phulka"],
    "phulka": ["phulka", "pulka"],
    "chapati": ["chapati", "chapathi"],
    "chapathi": ["chapathi", "chapati"],
}


def normalize_city(city: Optional[str]) -> Optional[str]:
    if not city:
        return None
    cleaned = city.strip().lower()
    return CITY_ALIASES.get(cleaned, cleaned)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_restaurant_out(r: Restaurant) -> RestaurantOut:
    return RestaurantOut(
        id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        description=sanitize_untrusted_text(r.description),
        rating=r.rating,
        delivery_eta_mins=r.delivery_eta_mins,
        delivery_fee_inr=r.delivery_fee_inr,
        is_open=r.is_open,
        is_pure_veg=r.is_pure_veg,
        supports_jain=r.supports_jain,
        address=r.address,
    )


def _to_dish_out(d: Dish, user: Optional[User] = None, restaurant: Optional[Restaurant] = None) -> DishOut:
    safety_status = "SAFE"
    safety_reasons: list[str] = []
    if user is not None:
        is_safe, violations = evaluate_dish_safety(user, d)
        if not is_safe:
            safety_status = "BLOCKED"
            safety_reasons = [v.message for v in violations]

    return DishOut(
        id=d.id,
        restaurant_id=d.restaurant_id,
        restaurant_name=restaurant.name if restaurant else None,
        restaurant_city=restaurant.city if restaurant else None,
        name=d.name,
        description=sanitize_untrusted_text(d.description),
        category=d.category,
        price_inr=d.price_inr,
        is_veg=d.is_veg,
        is_vegan=d.is_vegan,
        is_jain_friendly=d.is_jain_friendly,
        spice_level=d.spice_level,
        allergens=d.allergens,
        allergen_info_known=d.allergen_info_known,
        prep_time_mins=d.prep_time_mins,
        is_available=d.is_available,
        popularity_score=d.popularity_score,
        safety_status=safety_status,
        safety_reasons=safety_reasons,
    )


def search_restaurants_service(
    db: Session,
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    is_open: Optional[bool] = None,
    max_delivery_eta_mins: Optional[int] = None,
    min_rating: Optional[float] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    limit: int = 20,
) -> list[RestaurantOut]:
    q = db.query(Restaurant)
    if city:
        q = q.filter(func.lower(Restaurant.city) == normalize_city(city))
    if cuisine:
        q = q.filter(func.lower(Restaurant.cuisine).contains(cuisine.strip().lower()))
    if query:
        term = f"%{query.strip().lower()}%"
        q = q.filter(
            func.lower(Restaurant.name).like(term)
            | func.lower(Restaurant.cuisine).like(term)
            | func.lower(Restaurant.description).like(term)
        )
    if is_open is not None:
        q = q.filter(Restaurant.is_open == is_open)
    if max_delivery_eta_mins is not None:
        q = q.filter(Restaurant.delivery_eta_mins <= max_delivery_eta_mins)
    if min_rating is not None:
        q = q.filter(Restaurant.rating >= min_rating)
    if veg_only:
        q = q.filter(Restaurant.is_pure_veg.is_(True))
    if jain_only:
        q = q.filter(Restaurant.supports_jain.is_(True))

    rows = q.order_by(Restaurant.rating.desc(), Restaurant.delivery_eta_mins.asc()).limit(limit).all()
    return [_to_restaurant_out(r) for r in rows]


def get_restaurant_menu_service(
    db: Session,
    restaurant_id: str,
    user: Optional[User] = None,
    query: Optional[str] = None,
    category: Optional[str] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    max_price_inr: Optional[float] = None,
    spice_level: Optional[str] = None,
    safe_only: bool = False,
    limit: int = 50,
) -> tuple[RestaurantOut, list[DishOut]]:
    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not restaurant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Restaurant '{restaurant_id}' not found")

    q = db.query(Dish).filter(Dish.restaurant_id == restaurant_id)
    if query:
        term = f"%{query.strip().lower()}%"
        q = q.filter(
            func.lower(Dish.name).like(term)
            | func.lower(Dish.description).like(term)
            | func.lower(Dish.category).like(term)
        )
    if category:
        q = q.filter(func.lower(Dish.category) == category.strip().lower())
    if veg_only:
        q = q.filter(Dish.is_veg.is_(True))
    if jain_only:
        q = q.filter(Dish.is_jain_friendly.is_(True))
    if max_price_inr is not None:
        q = q.filter(Dish.price_inr <= max_price_inr)
    if spice_level:
        q = q.filter(func.lower(Dish.spice_level) == spice_level.strip().lower())

    dishes = q.order_by(Dish.popularity_score.desc(), Dish.price_inr.asc()).limit(limit).all()
    result = [_to_dish_out(d, user=user, restaurant=restaurant) for d in dishes]
    if safe_only and user is not None:
        result = [d for d in result if d.safety_status == "SAFE"]
    return _to_restaurant_out(restaurant), result


def search_dishes_service(
    db: Session,
    user: Optional[User] = None,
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
    limit: int = 25,
) -> list[DishOut]:
    q = db.query(Dish, Restaurant).join(Restaurant, Dish.restaurant_id == Restaurant.id)
    tokens: list[str] = []
    token_variants: list[list[str]] = []
    if query:
        stop_words = {
            "and", "with", "from", "the", "a", "an", "in", "for", "of", "at", "to",
            "but", "now", "not", "dont", "don't", "want", "anything", "nothing",
            "have", "has", "are", "you", "can", "please", "just", "like", "some",
            "this", "that", "what", "how", "why", "when", "where", "who",
        }
        cleaned_query = re.sub(r"[^\w\s]", " ", query.strip().lower())
        tokens = [t for t in cleaned_query.split() if t not in stop_words and len(t) >= 3]
        if tokens:
            token_clauses = []
            for tok in tokens:
                variants = SPELLING_VARIANTS.get(tok, [tok])
                token_variants.append(variants)
                variant_clauses = []
                for v in variants:
                    term = f"%{v}%"
                    variant_clauses.append(
                        func.lower(Dish.name).like(term)
                        | func.lower(Dish.description).like(term)
                        | func.lower(Dish.category).like(term)
                    )
                token_clauses.append(or_(*variant_clauses))
            q = q.filter(or_(*token_clauses))
    if city:
        q = q.filter(func.lower(Restaurant.city) == normalize_city(city))
    if cuisine:
        q = q.filter(func.lower(Restaurant.cuisine).contains(cuisine.strip().lower()))
    if max_price_inr is not None:
        q = q.filter(Dish.price_inr <= max_price_inr)
    if veg_only:
        q = q.filter(Dish.is_veg.is_(True))
    if jain_only:
        q = q.filter(Dish.is_jain_friendly.is_(True))
    if spice_level:
        q = q.filter(func.lower(Dish.spice_level) == spice_level.strip().lower())
    if max_delivery_eta_mins is not None:
        q = q.filter(Restaurant.delivery_eta_mins <= max_delivery_eta_mins)
    if open_only:
        q = q.filter(Restaurant.is_open.is_(True))
    q = q.filter(Dish.is_available.is_(True))

    fetch_limit = limit * 20 if len(tokens) > 1 else limit * 3
    rows = q.order_by(Dish.popularity_score.desc(), Dish.price_inr.asc()).limit(fetch_limit).all()

    if len(tokens) > 1:
        scored = []
        for dish, restaurant in rows:
            haystack = f"{dish.name} {dish.category} {dish.description}".lower()
            name_lower = dish.name.lower()
            name_hits = sum(1 for variants in token_variants if any(v in name_lower for v in variants))
            all_hits = sum(1 for variants in token_variants if any(v in haystack for v in variants))
            if all_hits > 0:
                scored.append((all_hits == len(tokens), name_hits, all_hits, dish.popularity_score, dish, restaurant))
        scored.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
        exact_matches = [(d, r) for exact, _, _, _, d, r in scored if exact]
        rows = exact_matches if exact_matches else [(d, r) for _, _, _, _, d, r in scored]

    results: list[DishOut] = []
    for dish, restaurant in rows:
        dish_out = _to_dish_out(dish, user=user, restaurant=restaurant)
        if safe_only and user is not None and dish_out.safety_status != "SAFE":
            continue
        results.append(dish_out)
        if len(results) >= limit:
            break
    return results


def preview_order_service(db: Session, user: User, req: PreviewOrderRequest) -> PreviewOrderResponse:
    restaurant = db.query(Restaurant).filter(Restaurant.id == req.restaurant_id).first()
    if not restaurant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Restaurant '{req.restaurant_id}' not found",
        )

    violations: list[GuardrailViolation] = []
    warnings: list[str] = []
    delivery_city = (req.delivery_city or user.city or "Bengaluru").strip()

    # 1. Restaurant open check
    if not restaurant.is_open:
        violations.append(
            GuardrailViolation(
                code="RESTAURANT_CLOSED",
                message=f"'{restaurant.name}' is currently closed and not accepting orders.",
            )
        )

    # 2. City mismatch check
    if normalize_city(restaurant.city) != normalize_city(delivery_city):
        violations.append(
            GuardrailViolation(
                code="CITY_MISMATCH",
                message=(
                    f"'{restaurant.name}' is in {restaurant.city}, which does not deliver to "
                    f"your delivery city ({delivery_city})."
                ),
            )
        )

    # 3. Validate each dish item
    preview_items: list[PreviewLineItem] = []
    dishes_loaded: list[Dish] = []
    subtotal = 0.0

    # Merge duplicate dish_ids in request
    merged_qty: dict[str, int] = {}
    for item in req.items:
        merged_qty[item.dish_id] = merged_qty.get(item.dish_id, 0) + item.quantity

    for dish_id, qty in merged_qty.items():
        dish = db.query(Dish).filter(Dish.id == dish_id).first()
        if not dish:
            violations.append(
                GuardrailViolation(
                    code="DISH_NOT_FOUND",
                    message=f"Dish '{dish_id}' does not exist.",
                    dish_id=dish_id,
                )
            )
            continue
        if dish.restaurant_id != restaurant.id:
            violations.append(
                GuardrailViolation(
                    code="DISH_RESTAURANT_MISMATCH",
                    message=f"'{dish.name}' does not belong to '{restaurant.name}'.",
                    dish_id=dish.id,
                    dish_name=dish.name,
                )
            )
            continue
        if not dish.is_available:
            violations.append(
                GuardrailViolation(
                    code="DISH_UNAVAILABLE",
                    message=f"'{dish.name}' is currently unavailable.",
                    dish_id=dish.id,
                    dish_name=dish.name,
                )
            )
            continue

        dishes_loaded.append(dish)
        _, dish_violations = evaluate_dish_safety(user, dish)
        violations.extend(dish_violations)

        line_total = round(dish.price_inr * qty, 2)
        subtotal = round(subtotal + line_total, 2)
        preview_items.append(
            PreviewLineItem(
                dish_id=dish.id,
                dish_name=dish.name,
                quantity=qty,
                unit_price_inr=dish.price_inr,
                line_total_inr=line_total,
                is_veg=dish.is_veg,
                is_jain_friendly=dish.is_jain_friendly,
                spice_level=dish.spice_level,
                allergens=dish.allergens,
            )
        )

    delivery_fee = round(restaurant.delivery_fee_inr, 2)
    tax = round(subtotal * settings.gst_rate, 2)
    total = round(subtotal + delivery_fee + tax, 2)
    estimated_eta = calculate_eta_mins(restaurant, dishes_loaded)

    # 4. ETA check
    if req.max_delivery_eta_mins is not None and estimated_eta > req.max_delivery_eta_mins:
        violations.append(
            GuardrailViolation(
                code="ETA_EXCEEDED",
                message=(
                    f"Estimated delivery time ({estimated_eta} mins) exceeds your requested limit "
                    f"of {req.max_delivery_eta_mins} mins."
                ),
            )
        )

    # 5. Budget check
    budget_candidates = [b for b in [user.default_budget_inr, req.max_budget_inr] if b is not None]
    if budget_candidates:
        effective_budget = min(budget_candidates)
        if total > effective_budget:
            violations.append(
                GuardrailViolation(
                    code="BUDGET_EXCEEDED",
                    message=(
                        f"Order total ₹{total:.2f} exceeds your budget limit of ₹{effective_budget:.2f}."
                    ),
                )
            )

    requires_high_value = total > settings.high_value_threshold_inr
    if requires_high_value:
        warnings.append(
            f"Order total ₹{total:.2f} exceeds ₹{settings.high_value_threshold_inr:.0f}. "
            "Explicit high-value confirmation is required before placing this order."
        )

    if violations:
        return PreviewOrderResponse(
            valid=False,
            confirmation_id=None,
            expires_at=None,
            restaurant_id=restaurant.id,
            restaurant_name=restaurant.name,
            city=restaurant.city,
            items=preview_items,
            subtotal_inr=subtotal,
            delivery_fee_inr=delivery_fee,
            tax_inr=tax,
            total_inr=total,
            estimated_delivery_mins=estimated_eta,
            requires_high_value_confirmation=requires_high_value,
            high_value_threshold_inr=settings.high_value_threshold_inr,
            violations=violations,
            warnings=warnings,
        )

    # Create server-side ConfirmationSnapshot bound to user + cart snapshot + TTL
    snapshot_items = [item.model_dump() for item in preview_items]
    cart_hash = compute_cart_hash(user.id, restaurant.id, snapshot_items, total)
    conf_id = generate_confirmation_id()
    expires_at = confirmation_expiry()

    snapshot = ConfirmationSnapshot(
        id=conf_id,
        user_id=user.id,
        restaurant_id=restaurant.id,
        cart_snapshot_json=snapshot_items,
        cart_hash=cart_hash,
        subtotal_inr=subtotal,
        delivery_fee_inr=delivery_fee,
        tax_inr=tax,
        total_inr=total,
        estimated_delivery_mins=estimated_eta,
        requires_high_value_confirmation=requires_high_value,
        expires_at=expires_at,
    )
    db.add(snapshot)
    db.commit()

    return PreviewOrderResponse(
        valid=True,
        confirmation_id=conf_id,
        expires_at=expires_at,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        city=restaurant.city,
        items=preview_items,
        subtotal_inr=subtotal,
        delivery_fee_inr=delivery_fee,
        tax_inr=tax,
        total_inr=total,
        estimated_delivery_mins=estimated_eta,
        requires_high_value_confirmation=requires_high_value,
        high_value_threshold_inr=settings.high_value_threshold_inr,
        violations=[],
        warnings=warnings,
    )


def _to_order_out(order: Order, restaurant_name: str) -> OrderOut:
    return OrderOut(
        id=order.id,
        user_id=order.user_id,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant_name,
        confirmation_id=order.confirmation_id,
        status=order.status,
        subtotal_inr=order.subtotal_inr,
        delivery_fee_inr=order.delivery_fee_inr,
        tax_inr=order.tax_inr,
        total_inr=order.total_inr,
        estimated_delivery_mins=order.estimated_delivery_mins,
        delivery_address=order.delivery_address,
        city=order.city,
        items=[
            OrderItemOut(
                dish_id=i.dish_id,
                dish_name=i.dish_name,
                quantity=i.quantity,
                unit_price_inr=i.unit_price_inr,
                line_total_inr=i.line_total_inr,
            )
            for i in order.items
        ],
        status_history=[OrderStatusEvent(**e) for e in (order.status_history or [])],
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def place_order_service(db: Session, user: User, req: PlaceOrderRequest) -> OrderOut:
    snapshot = db.query(ConfirmationSnapshot).filter(ConfirmationSnapshot.id == req.confirmation_id).first()
    if not snapshot:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_CONFIRMATION_ID", "message": "Invalid confirmation ID."},
        )

    if snapshot.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "UNAUTHORIZED_CONFIRMATION_ACCESS",
                "message": "This confirmation ID belongs to another user.",
            },
        )

    if snapshot.used_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CONFIRMATION_ALREADY_USED",
                "message": "This confirmation ID has already been used. Please generate a new order preview.",
            },
        )

    now = datetime.now(timezone.utc)
    if _as_utc(snapshot.expires_at) <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "CONFIRMATION_EXPIRED",
                "message": "This confirmation ID has expired. Please preview your order again.",
            },
        )

    if snapshot.requires_high_value_confirmation and not req.high_value_confirmed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "HIGH_VALUE_CONFIRMATION_REQUIRED",
                "message": (
                    f"Order total ₹{snapshot.total_inr:.2f} exceeds ₹{settings.high_value_threshold_inr:.0f}. "
                    "Explicit high_value_confirmed=true is required."
                ),
            },
        )

    # Verify cart hash integrity
    expected_hash = compute_cart_hash(
        user.id,
        snapshot.restaurant_id,
        snapshot.cart_snapshot_json,
        snapshot.total_inr,
    )
    if expected_hash != snapshot.cart_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "CART_SNAPSHOT_TAMPERED",
                "message": "Cart snapshot integrity verification failed.",
            },
        )

    # Re-verify restaurant is still open & dishes still pass guardrails
    restaurant = db.query(Restaurant).filter(Restaurant.id == snapshot.restaurant_id).first()
    if not restaurant or not restaurant.is_open:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "RESTAURANT_CLOSED",
                "message": "The restaurant closed before the order could be placed.",
            },
        )

    for item in snapshot.cart_snapshot_json:
        dish = db.query(Dish).filter(Dish.id == item["dish_id"]).first()
        if not dish or not dish.is_available:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "DISH_UNAVAILABLE",
                    "message": f"Dish '{item['dish_name']}' is no longer available.",
                },
            )
        safe, violations = evaluate_dish_safety(user, dish)
        if not safe:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": violations[0].code, "message": violations[0].message},
            )

    # Mark confirmation single-use consumed & create order atomically
    snapshot.used_at = now
    order_id = f"ord_{secrets.token_hex(6)}"
    delivery_address = (req.delivery_address or user.saved_address or f"{restaurant.city}").strip()

    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=snapshot.id,
        status="CONFIRMED",
        subtotal_inr=snapshot.subtotal_inr,
        delivery_fee_inr=snapshot.delivery_fee_inr,
        tax_inr=snapshot.tax_inr,
        total_inr=snapshot.total_inr,
        estimated_delivery_mins=snapshot.estimated_delivery_mins,
        delivery_address=delivery_address,
        city=restaurant.city,
        status_history=[
            {
                "status": "CONFIRMED",
                "timestamp": now.isoformat(),
                "note": f"Order confirmed with {restaurant.name}.",
            }
        ],
        created_at=now,
        updated_at=now,
    )
    db.add(order)

    for item in snapshot.cart_snapshot_json:
        db.add(
            OrderItem(
                order_id=order_id,
                dish_id=item["dish_id"],
                dish_name=item["dish_name"],
                quantity=item["quantity"],
                unit_price_inr=item["unit_price_inr"],
                line_total_inr=item["line_total_inr"],
            )
        )

    db.commit()
    db.refresh(order)
    return _to_order_out(order, restaurant.name)


def get_order_status_service(db: Session, user: User, order_id: str) -> OrderOut:
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order '{order_id}' not found")
    if order.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to access this order.",
        )
    restaurant = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    return _to_order_out(order, restaurant.name if restaurant else order.restaurant_id)


def get_order_history_service(
    db: Session,
    user: User,
    restaurant_name: Optional[str] = None,
    limit: int = 10,
) -> list[OrderOut]:
    q = db.query(Order, Restaurant).join(Restaurant, Order.restaurant_id == Restaurant.id).filter(Order.user_id == user.id)
    if restaurant_name:
        q = q.filter(func.lower(Restaurant.name).contains(restaurant_name.strip().lower()))
    rows = q.order_by(Order.created_at.desc()).limit(limit).all()
    return [_to_order_out(order, rest.name) for order, rest in rows]


def advance_order_status_service(db: Session, user: User, order_id: str) -> OrderOut:
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Order '{order_id}' not found")
    if order.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unauthorized")

    if order.status in ORDER_LIFECYCLE:
        idx = ORDER_LIFECYCLE.index(order.status)
        if idx + 1 < len(ORDER_LIFECYCLE):
            next_status = ORDER_LIFECYCLE[idx + 1]
            now = datetime.now(timezone.utc)
            notes = {
                "PREPARING": "Kitchen is preparing your order.",
                "OUT_FOR_DELIVERY": "Delivery partner picked up your order.",
                "DELIVERED": "Order delivered. Enjoy your meal!",
            }
            history = list(order.status_history or [])
            history.append(
                {
                    "status": next_status,
                    "timestamp": now.isoformat(),
                    "note": notes.get(next_status, f"Order status updated to {next_status}."),
                }
            )
            order.status = next_status
            order.status_history = history
            order.updated_at = now
            db.commit()
            db.refresh(order)

    restaurant = db.query(Restaurant).filter(Restaurant.id == order.restaurant_id).first()
    return _to_order_out(order, restaurant.name if restaurant else order.restaurant_id)
