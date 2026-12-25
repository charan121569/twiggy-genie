import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.agent import run_genie_turn
from app.auth import (
    create_access_token,
    get_current_user,
    get_user_from_token,
    hash_password,
    verify_password,
)
from app.commerce import (
    advance_order_status_service,
    get_order_history_service,
    get_order_status_service,
    get_restaurant_menu_service,
    place_order_service,
    preview_order_service,
    search_dishes_service,
    search_restaurants_service,
)
from app.config import get_settings
from app.database import Base, SessionLocal, engine, get_db
from app.mcp_server import mcp_bearer_token_var, mcp_server
from app.models import Dish, GroupCart, GroupCartItem, Restaurant, Review, User
from app.schemas import (
    AddGroupCartItemRequest,
    ChatRequest,
    ChatResponse,
    CreateGroupCartRequest,
    DishOut,
    GroupCartItemOut,
    GroupCartOut,
    LoginRequest,
    OrderOut,
    PlaceOrderRequest,
    PreviewOrderRequest,
    PreviewOrderResponse,
    RegisterRequest,
    RestaurantOut,
    TestTokenRequest,
    TokenResponse,
    UpdateProfileRequest,
    UserProfileOut,
)
from app.seed import seed_database

settings = get_settings()

# Build Streamable HTTP Starlette app from official MCP SDK
mcp_http_app = mcp_server.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    json_response=False,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()

    async with mcp_server.session_manager.run():
        yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Genie Food Ordering Platform with Commerce API, Guardrails, Streamable HTTP MCP Server, and Tool-Calling Agent.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def mcp_bearer_auth_middleware(request: Request, call_next):
    if request.url.path.startswith("/mcp"):
        auth_header = request.headers.get("authorization") or request.headers.get("Authorization")
        if not auth_header or not auth_header.lower().startswith("bearer "):
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"error": "Missing Bearer token for MCP endpoint"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = auth_header.split(" ", 1)[1].strip()
        db = SessionLocal()
        try:
            get_user_from_token(token, db)
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": exc.detail},
                headers={"WWW-Authenticate": "Bearer"},
            )
        finally:
            db.close()

        reset_token = mcp_bearer_token_var.set(token)
        try:
            return await call_next(request)
        finally:
            mcp_bearer_token_var.reset(reset_token)

    return await call_next(request)


# Mount official MCP Streamable HTTP app at /mcp
app.mount("/mcp", mcp_http_app)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    return {
        "status": "ok",
        "restaurants": db.query(Restaurant).count(),
        "dishes": db.query(Dish).count(),
        "users": db.query(User).count(),
    }


# --- Auth & Profile Endpoints ---

@app.post("/api/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.email == req.email.lower()).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    user = User(
        email=req.email.lower(),
        name=req.name,
        password_hash=hash_password(req.password),
        city=req.city,
        dietary_preference=req.dietary_preference,
        jain_friendly=req.jain_friendly,
        allergies=[a.strip().lower() for a in req.allergies if a.strip()],
        default_budget_inr=req.default_budget_inr,
        saved_address=req.saved_address,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token(user.id, user.email)
    return TokenResponse(access_token=token, user_id=user.id, email=user.email, name=user.name)


@app.post("/api/auth/login", response_model=TokenResponse)
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == req.email.lower()).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    token = create_access_token(user.id, user.email)
    return TokenResponse(access_token=token, user_id=user.id, email=user.email, name=user.name)


@app.post("/api/auth/test-token", response_model=TokenResponse)
def issue_test_token(req: Optional[TestTokenRequest] = None, db: Session = Depends(get_db)):
    """Issue a Bearer JWT for demo/evaluation users (for MCP Inspector & automated evals)."""
    user = None
    if req and req.user_id:
        user = db.query(User).filter(User.id == req.user_id).first()
    elif req and req.email:
        user = db.query(User).filter(User.email == req.email.lower()).first()
    else:
        user = db.query(User).filter(User.email == "demo@genie.food").first()

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Test user not found")

    token = create_access_token(user.id, user.email)
    return TokenResponse(access_token=token, user_id=user.id, email=user.email, name=user.name)


@app.get("/api/profile", response_model=UserProfileOut)
def get_profile(current_user: User = Depends(get_current_user)):
    return UserProfileOut(
        id=current_user.id,
        email=current_user.email,
        name=current_user.name,
        city=current_user.city,
        dietary_preference=current_user.dietary_preference,
        jain_friendly=current_user.jain_friendly,
        allergies=current_user.allergies or [],
        default_budget_inr=current_user.default_budget_inr,
        saved_address=current_user.saved_address,
    )


@app.put("/api/profile", response_model=UserProfileOut)
def update_profile(
    req: UpdateProfileRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if req.name is not None:
        current_user.name = req.name
    if req.city is not None:
        current_user.city = req.city
    if req.dietary_preference is not None:
        current_user.dietary_preference = req.dietary_preference
    if req.jain_friendly is not None:
        current_user.jain_friendly = req.jain_friendly
    if req.allergies is not None:
        current_user.allergies = [a.strip().lower() for a in req.allergies if a.strip()]
    if req.default_budget_inr is not None:
        current_user.default_budget_inr = req.default_budget_inr
    if req.saved_address is not None:
        current_user.saved_address = req.saved_address
    db.commit()
    db.refresh(current_user)
    return get_profile(current_user)


# --- Commerce API Endpoints ---

@app.get("/api/restaurants", response_model=list[RestaurantOut])
def list_restaurants(
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    is_open: Optional[bool] = None,
    max_delivery_eta_mins: Optional[int] = None,
    min_rating: Optional[float] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    limit: int = Query(default=20, ge=1, le=120),
    db: Session = Depends(get_db),
):
    return search_restaurants_service(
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


@app.get("/api/restaurants/{restaurant_id}/menu")
def get_menu(
    restaurant_id: str,
    query: Optional[str] = None,
    category: Optional[str] = None,
    veg_only: Optional[bool] = None,
    jain_only: Optional[bool] = None,
    max_price_inr: Optional[float] = None,
    spice_level: Optional[str] = None,
    safe_only: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    restaurant, dishes = get_restaurant_menu_service(
        db=db,
        restaurant_id=restaurant_id,
        user=current_user,
        query=query,
        category=category,
        veg_only=veg_only,
        jain_only=jain_only,
        max_price_inr=max_price_inr,
        spice_level=spice_level,
        safe_only=safe_only,
    )
    return {"restaurant": restaurant, "dishes": dishes}


@app.get("/api/dishes", response_model=list[DishOut])
def list_dishes(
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
    limit: int = Query(default=25, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return search_dishes_service(
        db=db,
        user=current_user,
        query=query,
        city=city,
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


@app.post("/api/orders/preview", response_model=PreviewOrderResponse)
def preview_order_endpoint(
    req: PreviewOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return preview_order_service(db=db, user=current_user, req=req)


@app.post("/api/orders/place", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def place_order_endpoint(
    req: PlaceOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return place_order_service(db=db, user=current_user, req=req)


@app.get("/api/orders", response_model=list[OrderOut])
def list_orders(
    restaurant_name: Optional[str] = None,
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_order_history_service(db=db, user=current_user, restaurant_name=restaurant_name, limit=limit)


@app.get("/api/orders/{order_id}", response_model=OrderOut)
def get_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return get_order_status_service(db=db, user=current_user, order_id=order_id)


@app.post("/api/orders/{order_id}/advance", response_model=OrderOut)
def advance_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return advance_order_status_service(db=db, user=current_user, order_id=order_id)


@app.get("/api/orders/{order_id}/events")
async def stream_order_events(
    order_id: str,
    token: Optional[str] = Query(default=None),
    request: Request = None,  # type: ignore[assignment]
):
    """Bonus A: SSE live order status stream."""
    auth_header = request.headers.get("authorization") if request else None
    bearer = None
    if auth_header and auth_header.lower().startswith("bearer "):
        bearer = auth_header.split(" ", 1)[1].strip()
    elif token:
        bearer = token

    if not bearer:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer token")

    db = SessionLocal()
    try:
        user = get_user_from_token(bearer, db)
        order_out = get_order_status_service(db, user, order_id)
    finally:
        db.close()

    async def event_generator():
        current = order_out
        yield f"data: {current.model_dump_json()}\n\n"
        for _ in range(4):
            if current.status == "DELIVERED":
                break
            await asyncio.sleep(2.0)
            db_inner = SessionLocal()
            try:
                user_inner = db_inner.query(User).filter(User.id == user.id).first()
                current = advance_order_status_service(db_inner, user_inner, order_id)
                yield f"data: {current.model_dump_json()}\n\n"
            finally:
                db_inner.close()

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# --- Bonus D: Group Ordering Endpoints ---

def _to_group_cart_out(db: Session, gc: GroupCart) -> GroupCartOut:
    rest = db.query(Restaurant).filter(Restaurant.id == gc.restaurant_id).first()
    items_out: list[GroupCartItemOut] = []
    subtotal = 0.0
    for item in gc.items:
        dish = db.query(Dish).filter(Dish.id == item.dish_id).first()
        price = dish.price_inr if dish else 0.0
        subtotal = round(subtotal + price * item.quantity, 2)
        items_out.append(
            GroupCartItemOut(
                id=item.id,
                dish_id=item.dish_id,
                dish_name=dish.name if dish else item.dish_id,
                unit_price_inr=price,
                quantity=item.quantity,
                added_by_user_id=item.added_by_user_id,
                added_by_name=item.added_by_name,
            )
        )
    return GroupCartOut(
        id=gc.id,
        share_token=gc.share_token,
        owner_user_id=gc.owner_user_id,
        restaurant_id=gc.restaurant_id,
        restaurant_name=rest.name if rest else gc.restaurant_id,
        status=gc.status,
        items=items_out,
        subtotal_inr=subtotal,
    )


@app.post("/api/group-carts", response_model=GroupCartOut, status_code=status.HTTP_201_CREATED)
def create_group_cart(
    req: CreateGroupCartRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rest = db.query(Restaurant).filter(Restaurant.id == req.restaurant_id).first()
    if not rest:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restaurant not found")
    gc = GroupCart(
        id=f"grp_{secrets.token_hex(5)}",
        share_token=secrets.token_urlsafe(12),
        owner_user_id=current_user.id,
        restaurant_id=rest.id,
        status="OPEN",
    )
    db.add(gc)
    db.commit()
    db.refresh(gc)
    return _to_group_cart_out(db, gc)


@app.get("/api/group-carts/{share_token}", response_model=GroupCartOut)
def get_group_cart(
    share_token: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gc = db.query(GroupCart).filter(GroupCart.share_token == share_token).first()
    if not gc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group cart not found")
    return _to_group_cart_out(db, gc)


@app.post("/api/group-carts/{share_token}/items", response_model=GroupCartOut)
def add_group_cart_item(
    share_token: str,
    req: AddGroupCartItemRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gc = db.query(GroupCart).filter(GroupCart.share_token == share_token).first()
    if not gc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group cart not found")
    if gc.status != "OPEN":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Group cart is no longer open")
    dish = db.query(Dish).filter(Dish.id == req.dish_id, Dish.restaurant_id == gc.restaurant_id).first()
    if not dish:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dish not found at this restaurant")

    db.add(
        GroupCartItem(
            group_cart_id=gc.id,
            added_by_user_id=current_user.id,
            added_by_name=current_user.name,
            dish_id=dish.id,
            quantity=req.quantity,
        )
    )
    db.commit()
    db.refresh(gc)
    return _to_group_cart_out(db, gc)


@app.post("/api/group-carts/{share_token}/checkout", response_model=PreviewOrderResponse)
def checkout_group_cart(
    share_token: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    gc = db.query(GroupCart).filter(GroupCart.share_token == share_token).first()
    if not gc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group cart not found")
    if gc.owner_user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the group cart owner is authorized to checkout.",
        )
    if not gc.items:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Group cart is empty")

    from app.schemas import CartItemIn
    preview = preview_order_service(
        db=db,
        user=current_user,
        req=PreviewOrderRequest(
            restaurant_id=gc.restaurant_id,
            items=[CartItemIn(dish_id=i.dish_id, quantity=i.quantity) for i in gc.items],
        ),
    )
    if preview.valid:
        gc.status = "CHECKED_OUT"
        db.commit()
    return preview


# --- Community Reviews & Group Hub ---

@app.get("/api/reviews")
def list_reviews(
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
):
    rows = db.query(Review).order_by(Review.created_at.desc()).limit(limit).all()
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "user_name": r.user_name,
            "restaurant_id": r.restaurant_id,
            "restaurant_name": r.restaurant_name,
            "dish_name": r.dish_name,
            "rating": r.rating,
            "comment": r.comment,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@app.post("/api/reviews", status_code=status.HTTP_201_CREATED)
def create_review(
    payload: dict,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rest_id = payload.get("restaurant_id") or "rest_001"
    rest = db.query(Restaurant).filter(Restaurant.id == rest_id).first()
    if not rest:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restaurant not found")
    rating = max(1, min(5, int(payload.get("rating") or 5)))
    comment = str(payload.get("comment") or "").strip()
    if not comment:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Review comment cannot be empty")
    rev = Review(
        user_id=current_user.id,
        user_name=current_user.name,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        dish_name=(payload.get("dish_name") or "").strip() or None,
        rating=rating,
        comment=comment,
    )
    db.add(rev)
    db.commit()
    db.refresh(rev)
    return {
        "id": rev.id,
        "user_id": rev.user_id,
        "user_name": rev.user_name,
        "restaurant_id": rev.restaurant_id,
        "restaurant_name": rev.restaurant_name,
        "dish_name": rev.dish_name,
        "rating": rev.rating,
        "comment": rev.comment,
        "created_at": rev.created_at.isoformat(),
    }


# --- Genie Chat Endpoint ---

@app.post("/api/chat", response_model=ChatResponse)
async def chat_with_genie(
    req: ChatRequest,
    current_user: User = Depends(get_current_user),
):
    return await run_genie_turn(user=current_user, message=req.message, session_id=req.session_id)


# --- Static UI ---

static_dir = Path(__file__).resolve().parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
def serve_index():
    index_path = static_dir / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return {"message": "Genie Food Ordering API is running. Visit /docs for OpenAPI."}
