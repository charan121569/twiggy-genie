import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True, default=new_uuid)
    email = Column(String(255), unique=True, index=True, nullable=False)
    name = Column(String(120), nullable=False)
    password_hash = Column(String(255), nullable=False)
    city = Column(String(80), nullable=False, default="Bengaluru")
    dietary_preference = Column(String(32), nullable=False, default="non_veg")  # veg, non_veg, vegan, eggetarian
    jain_friendly = Column(Boolean, nullable=False, default=False)
    allergies = Column(JSON, nullable=False, default=list)
    default_budget_inr = Column(Float, nullable=True)
    saved_address = Column(String(255), nullable=False, default="Indiranagar, Bengaluru")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    orders = relationship("Order", back_populates="user", cascade="all, delete-orphan")
    confirmations = relationship("ConfirmationSnapshot", back_populates="user", cascade="all, delete-orphan")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id = Column(String(64), primary_key=True)
    name = Column(String(160), index=True, nullable=False)
    city = Column(String(80), index=True, nullable=False)
    cuisine = Column(String(120), index=True, nullable=False)
    description = Column(Text, nullable=False, default="")
    rating = Column(Float, nullable=False, default=4.2)
    delivery_eta_mins = Column(Integer, nullable=False, default=30)
    delivery_fee_inr = Column(Float, nullable=False, default=35.0)
    is_open = Column(Boolean, nullable=False, default=True)
    is_pure_veg = Column(Boolean, nullable=False, default=False)
    supports_jain = Column(Boolean, nullable=False, default=False)
    address = Column(String(255), nullable=False, default="")
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    open_hours = Column(String(64), nullable=True)
    price_band = Column(Integer, nullable=True)

    dishes = relationship("Dish", back_populates="restaurant", cascade="all, delete-orphan")


class Dish(Base):
    __tablename__ = "dishes"

    id = Column(String(64), primary_key=True)
    restaurant_id = Column(String(64), ForeignKey("restaurants.id", ondelete="CASCADE"), index=True, nullable=False)
    name = Column(String(160), index=True, nullable=False)
    description = Column(Text, nullable=False, default="")
    category = Column(String(80), index=True, nullable=False, default="Mains")
    price_inr = Column(Float, nullable=False)
    is_veg = Column(Boolean, nullable=False, default=True)
    is_vegan = Column(Boolean, nullable=False, default=False)
    is_jain_friendly = Column(Boolean, nullable=False, default=False)
    spice_level = Column(String(24), nullable=False, default="medium")  # mild, medium, spicy
    spice_score = Column(Integer, nullable=True)  # original 0..5 score from dataset
    allergens = Column(JSON, nullable=True)  # None means missing allergen information
    allergen_info_known = Column(Boolean, nullable=False, default=True)
    prep_time_mins = Column(Integer, nullable=False, default=15)
    is_available = Column(Boolean, nullable=False, default=True)
    popularity_score = Column(Float, nullable=False, default=4.0)

    restaurant = relationship("Restaurant", back_populates="dishes")


class ConfirmationSnapshot(Base):
    __tablename__ = "confirmation_snapshots"

    id = Column(String(80), primary_key=True)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    restaurant_id = Column(String(64), ForeignKey("restaurants.id", ondelete="CASCADE"), nullable=False)
    cart_snapshot_json = Column(JSON, nullable=False)
    cart_hash = Column(String(64), nullable=False)
    subtotal_inr = Column(Float, nullable=False)
    delivery_fee_inr = Column(Float, nullable=False)
    tax_inr = Column(Float, nullable=False)
    total_inr = Column(Float, nullable=False)
    estimated_delivery_mins = Column(Integer, nullable=False)
    requires_high_value_confirmation = Column(Boolean, nullable=False, default=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    user = relationship("User", back_populates="confirmations")
    restaurant = relationship("Restaurant")


class Order(Base):
    __tablename__ = "orders"

    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    restaurant_id = Column(String(64), ForeignKey("restaurants.id"), nullable=False)
    confirmation_id = Column(String(80), ForeignKey("confirmation_snapshots.id"), unique=True, nullable=False)
    status = Column(String(32), nullable=False, default="CONFIRMED")
    subtotal_inr = Column(Float, nullable=False)
    delivery_fee_inr = Column(Float, nullable=False)
    tax_inr = Column(Float, nullable=False)
    total_inr = Column(Float, nullable=False)
    estimated_delivery_mins = Column(Integer, nullable=False)
    delivery_address = Column(String(255), nullable=False)
    city = Column(String(80), nullable=False)
    status_history = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    user = relationship("User", back_populates="orders")
    restaurant = relationship("Restaurant")
    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(String(64), primary_key=True, default=new_uuid)
    order_id = Column(String(64), ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False)
    dish_id = Column(String(64), ForeignKey("dishes.id"), nullable=False)
    dish_name = Column(String(160), nullable=False)
    quantity = Column(Integer, nullable=False)
    unit_price_inr = Column(Float, nullable=False)
    line_total_inr = Column(Float, nullable=False)

    order = relationship("Order", back_populates="items")


class GroupCart(Base):
    __tablename__ = "group_carts"

    id = Column(String(64), primary_key=True)
    share_token = Column(String(80), unique=True, index=True, nullable=False)
    owner_user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    restaurant_id = Column(String(64), ForeignKey("restaurants.id"), nullable=False)
    status = Column(String(32), nullable=False, default="OPEN")  # OPEN, CHECKED_OUT, CLOSED
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    items = relationship("GroupCartItem", back_populates="group_cart", cascade="all, delete-orphan")
    restaurant = relationship("Restaurant")


class GroupCartItem(Base):
    __tablename__ = "group_cart_items"

    id = Column(String(64), primary_key=True, default=new_uuid)
    group_cart_id = Column(String(64), ForeignKey("group_carts.id", ondelete="CASCADE"), index=True, nullable=False)
    added_by_user_id = Column(String(64), ForeignKey("users.id"), nullable=False)
    added_by_name = Column(String(120), nullable=False)
    dish_id = Column(String(64), ForeignKey("dishes.id"), nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    group_cart = relationship("GroupCart", back_populates="items")
    dish = relationship("Dish")


class Review(Base):
    __tablename__ = "reviews"

    id = Column(String(64), primary_key=True, default=new_uuid)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    user_name = Column(String(120), nullable=False)
    restaurant_id = Column(String(64), ForeignKey("restaurants.id"), nullable=False)
    restaurant_name = Column(String(160), nullable=False)
    dish_name = Column(String(160), nullable=True)
    rating = Column(Integer, nullable=False, default=5)
    comment = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
