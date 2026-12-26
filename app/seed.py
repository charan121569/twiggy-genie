"""Idempotent database seeder importing the original 120 restaurants and 3,000 dishes from dataset/."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.models import ConfirmationSnapshot, Dish, Order, OrderItem, Restaurant, Review, User

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATASET_DIR = PROJECT_ROOT / "dataset"

REQUIRED_RESTAURANT_FIELDS = ("id", "name", "city", "cuisine", "is_open")
REQUIRED_DISH_FIELDS = ("id", "restaurant_id", "name", "veg_type", "price", "prep_minutes")


def _derive_category(dish_name: str) -> str:
    lower = dish_name.lower()
    if any(k in lower for k in ("biryani", "pulao")):
        return "Biryani"
    if any(k in lower for k in ("dosa", "idli", "upma", "vada", "pongal", "uttapam", "appam", "poha")):
        return "Tiffin"
    if any(k in lower for k in ("naan", "roti", "paratha", "parotta", "phulka", "chapathi", "kulcha", "bhature")):
        return "Breads"
    if any(k in lower for k in ("cake", "pastry", "brownie", "cheesecake")):
        return "Cakes"
    if any(k in lower for k in ("jamun", "kheer", "halwa", "payasam", "rasmalai", "rasgulla", "kulfi", "jalebi", "mysore pak")):
        return "Desserts"
    if any(k in lower for k in ("lassi", "chai", "coffee", "juice", "shake", "tea")):
        return "Beverages"
    if any(k in lower for k in ("tikka", "65", "manchurian", "kebab", "pakora", "samosa", "chaat")):
        return "Starters"
    return "Mains"


def _map_spice_level(score: int) -> str:
    if score <= 1:
        return "mild"
    if score <= 3:
        return "medium"
    return "spicy"


def _load_and_validate_dataset() -> tuple[list[dict], list[dict]]:
    rest_path = DATASET_DIR / "restaurants.json"
    dish_path = DATASET_DIR / "dishes.json"
    if not rest_path.exists():
        raise FileNotFoundError(f"Missing original dataset file: {rest_path}")
    if not dish_path.exists():
        raise FileNotFoundError(f"Missing original dataset file: {dish_path}")

    try:
        with rest_path.open("r", encoding="utf-8") as f:
            restaurants_raw = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {rest_path}: {exc}") from exc

    try:
        with dish_path.open("r", encoding="utf-8") as f:
            dishes_raw = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {dish_path}: {exc}") from exc

    if not isinstance(restaurants_raw, list) or len(restaurants_raw) != 120:
        raise ValueError(
            f"dataset/restaurants.json must contain exactly 120 restaurants (found {len(restaurants_raw) if isinstance(restaurants_raw, list) else type(restaurants_raw).__name__})."
        )
    if not isinstance(dishes_raw, list) or len(dishes_raw) != 3000:
        raise ValueError(
            f"dataset/dishes.json must contain exactly 3,000 dishes (found {len(dishes_raw) if isinstance(dishes_raw, list) else type(dishes_raw).__name__})."
        )

    rest_ids: set[str] = set()
    for idx, r in enumerate(restaurants_raw):
        for field in REQUIRED_RESTAURANT_FIELDS:
            if field not in r or r[field] is None or r[field] == "":
                raise ValueError(f"Restaurant record #{idx} missing mandatory field '{field}': {r}")
        if r["id"] in rest_ids:
            raise ValueError(f"Duplicate restaurant ID '{r['id']}' in dataset/restaurants.json.")
        rest_ids.add(r["id"])

    dish_ids: set[str] = set()
    for idx, d in enumerate(dishes_raw):
        for field in REQUIRED_DISH_FIELDS:
            if field not in d or d[field] is None or d[field] == "":
                raise ValueError(f"Dish record #{idx} missing mandatory field '{field}': {d}")
        if d["id"] in dish_ids:
            raise ValueError(f"Duplicate dish ID '{d['id']}' in dataset/dishes.json.")
        dish_ids.add(d["id"])
        if d["restaurant_id"] not in rest_ids:
            raise ValueError(
                f"Dish '{d['id']}' references unknown restaurant_id '{d['restaurant_id']}'."
            )

    return restaurants_raw, dishes_raw


def _ensure_seed_users(db: Session) -> None:
    demo_users = [
        {
            "id": "user_demo",
            "email": "demo@genie.food",
            "name": "Aarav Sharma",
            "city": "Bengaluru",
            "dietary_preference": "non_veg",
            "jain_friendly": False,
            "allergies": [],
            "default_budget_inr": None,
            "saved_address": "100 Feet Road, Indiranagar, Bengaluru",
        },
        {
            "id": "user_veg",
            "email": "veg@genie.food",
            "name": "Priya Nair",
            "city": "Bengaluru",
            "dietary_preference": "veg",
            "jain_friendly": False,
            "allergies": ["peanuts"],
            "default_budget_inr": 800.0,
            "saved_address": "Koramangala 4th Block, Bengaluru",
        },
        {
            "id": "user_jain",
            "email": "jain@genie.food",
            "name": "Rohan Jain",
            "city": "Bengaluru",
            "dietary_preference": "veg",
            "jain_friendly": True,
            "allergies": ["peanuts", "shellfish"],
            "default_budget_inr": 1000.0,
            "saved_address": "Jayanagar 3rd Block, Bengaluru",
        },
    ]

    pw_hash = hash_password("genie1234")
    for u_data in demo_users:
        if not db.query(User).filter(User.email == u_data["email"]).first():
            db.add(User(password_hash=pw_hash, **u_data))
    db.commit()


def _ensure_seed_order_and_reviews(db: Session) -> None:
    # Seed a past order for demo@genie.food at R001 (Chaat Hub 1) for preference memory
    if not db.query(Order).filter(Order.user_id == "user_demo").first():
        r001 = db.query(Restaurant).filter(Restaurant.id == "R001").first()
        d0001 = db.query(Dish).filter(Dish.id == "D0001").first()
        d0003 = db.query(Dish).filter(Dish.id == "D0003").first()
        if r001 and d0001 and d0003:
            now = datetime.now(timezone.utc) - timedelta(days=2)
            conf_id = "conf_seed_demo_r001_001"
            subtotal = float(d0001.price_inr + d0003.price_inr)
            delivery_fee = float(r001.delivery_fee_inr)
            tax = round(subtotal * 0.05, 2)
            total = round(subtotal + delivery_fee + tax, 2)
            snap_items = [
                {
                    "dish_id": d0001.id,
                    "dish_name": d0001.name,
                    "quantity": 1,
                    "unit_price_inr": float(d0001.price_inr),
                    "line_total_inr": float(d0001.price_inr),
                },
                {
                    "dish_id": d0003.id,
                    "dish_name": d0003.name,
                    "quantity": 1,
                    "unit_price_inr": float(d0003.price_inr),
                    "line_total_inr": float(d0003.price_inr),
                },
            ]
            if not db.query(ConfirmationSnapshot).filter(ConfirmationSnapshot.id == conf_id).first():
                db.add(
                    ConfirmationSnapshot(
                        id=conf_id,
                        user_id="user_demo",
                        restaurant_id=r001.id,
                        cart_snapshot_json=snap_items,
                        cart_hash="seed_hash",
                        subtotal_inr=subtotal,
                        delivery_fee_inr=delivery_fee,
                        tax_inr=tax,
                        total_inr=total,
                        estimated_delivery_mins=r001.delivery_eta_mins,
                        requires_high_value_confirmation=False,
                        expires_at=now + timedelta(minutes=5),
                        used_at=now,
                        created_at=now,
                    )
                )
            order = Order(
                id="ord_seed_001",
                user_id="user_demo",
                restaurant_id=r001.id,
                confirmation_id=conf_id,
                status="DELIVERED",
                subtotal_inr=subtotal,
                delivery_fee_inr=delivery_fee,
                tax_inr=tax,
                total_inr=total,
                estimated_delivery_mins=r001.delivery_eta_mins,
                delivery_address="100 Feet Road, Indiranagar, Bengaluru",
                city=r001.city,
                status_history=[
                    {"status": "CONFIRMED", "timestamp": now.isoformat(), "note": "Order confirmed."},
                    {"status": "DELIVERED", "timestamp": (now + timedelta(minutes=25)).isoformat(), "note": "Delivered."},
                ],
                created_at=now,
                updated_at=now + timedelta(minutes=25),
            )
            db.add(order)
            for item in snap_items:
                db.add(OrderItem(order_id="ord_seed_001", **item))
            db.commit()

    if db.query(Review).count() == 0:
        r001 = db.query(Restaurant).filter(Restaurant.id == "R001").first()
        r002 = db.query(Restaurant).filter(Restaurant.id == "R002").first()
        if r001:
            db.add(
                Review(
                    user_id="user_demo",
                    user_name="Aarav Sharma",
                    restaurant_id=r001.id,
                    restaurant_name=r001.name,
                    dish_name="Mysore Masala Dosa",
                    rating=5,
                    comment="Crisp dosa and authentic chutney — arrived hot!",
                )
            )
            db.add(
                Review(
                    user_id="user_veg",
                    user_name="Priya Nair",
                    restaurant_id=r001.id,
                    restaurant_name=r001.name,
                    dish_name="Rava Upma",
                    rating=5,
                    comment="Fresh South Indian breakfast and clear allergen tags.",
                )
            )
        if r002:
            db.add(
                Review(
                    user_id="user_jain",
                    user_name="Rohan Jain",
                    restaurant_id=r002.id,
                    restaurant_name=r002.name,
                    dish_name="South Indian",
                    rating=4,
                    comment="Great Mumbai spot with clear Jain-friendly dish options.",
                )
            )
        db.commit()


def seed_database(db: Session) -> dict:
    """Idempotently import the original 120 restaurants and 3,000 dishes from dataset/."""
    existing_rests = db.query(Restaurant).count()
    existing_dishes = db.query(Dish).count()
    has_original_r001 = db.query(Restaurant).filter(Restaurant.id == "R001").first() is not None

    if existing_rests == 120 and existing_dishes == 3000 and has_original_r001:
        _ensure_seed_users(db)
        _ensure_seed_order_and_reviews(db)
        return {"restaurants": existing_rests, "dishes": existing_dishes, "seeded": False}

    restaurants_raw, dishes_raw = _load_and_validate_dataset()

    # Group dishes by restaurant_id to compute accurate pure-veg and Jain flags from actual dataset dishes
    dishes_by_rest: dict[str, list[dict]] = {}
    for d in dishes_raw:
        dishes_by_rest.setdefault(d["restaurant_id"], []).append(d)

    restaurants: list[Restaurant] = []
    for r in restaurants_raw:
        r_dishes = dishes_by_rest.get(r["id"], [])
        is_pure_veg = bool(r_dishes) and all(d["veg_type"] == "veg" for d in r_dishes)
        supports_jain = any(bool(d.get("jain_friendly", False)) for d in r_dishes)
        price_band = int(r.get("price_band") or 2)
        delivery_fee = float(20 + price_band * 5)
        base_eta = int(18 + price_band * 3)

        restaurants.append(
            Restaurant(
                id=r["id"],
                name=r["name"],
                city=r["city"],
                cuisine=r["cuisine"],
                description=r.get("description") or "",
                rating=float(r.get("rating") or 4.0),
                delivery_eta_mins=base_eta,
                delivery_fee_inr=delivery_fee,
                is_open=bool(r["is_open"]),
                is_pure_veg=is_pure_veg,
                supports_jain=supports_jain,
                address=f"{r['city']} ({r.get('open_hours', '10:00-23:00')})",
                lat=r.get("lat"),
                lng=r.get("lng"),
                open_hours=r.get("open_hours"),
                price_band=price_band,
            )
        )

    dishes: list[Dish] = []
    for d in dishes_raw:
        veg_type = str(d["veg_type"]).lower()
        is_veg = veg_type == "veg"
        allergens_raw = d.get("allergens")
        allergen_info_known = allergens_raw is not None
        allergens_list = list(allergens_raw) if allergens_raw is not None else None
        has_dairy_or_egg = any(a in ("dairy", "egg", "eggs") for a in (allergens_list or []))
        is_vegan = is_veg and not has_dairy_or_egg
        spice_score = int(d.get("spice_level") if d.get("spice_level") is not None else 2)

        dishes.append(
            Dish(
                id=d["id"],
                restaurant_id=d["restaurant_id"],
                name=d["name"],
                description=f"{d['name']} ({veg_type}) — prep {d['prep_minutes']} mins.",
                category=_derive_category(d["name"]),
                price_inr=float(d["price"]),
                is_veg=is_veg,
                is_vegan=is_vegan,
                is_jain_friendly=bool(d.get("jain_friendly", False)),
                spice_level=_map_spice_level(spice_score),
                spice_score=spice_score,
                allergens=allergens_list,
                allergen_info_known=allergen_info_known,
                prep_time_mins=int(d["prep_minutes"]),
                is_available=True,
                popularity_score=float(d.get("rating") or 4.0),
            )
        )

    db.bulk_save_objects(restaurants)
    db.bulk_save_objects(dishes)
    db.commit()

    imported_rests = db.query(Restaurant).count()
    imported_dishes = db.query(Dish).count()
    if imported_rests != 120 or imported_dishes != 3000:
        raise RuntimeError(
            f"Dataset import count mismatch: expected 120 restaurants and 3,000 dishes, "
            f"got {imported_rests} restaurants and {imported_dishes} dishes."
        )

    _ensure_seed_users(db)
    _ensure_seed_order_and_reviews(db)

    return {"restaurants": imported_rests, "dishes": imported_dishes, "seeded": True}
