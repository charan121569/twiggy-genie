import uuid
from fastapi.testclient import TestClient

from tests.conftest import get_token


def test_seed_counts_120_restaurants_3000_dishes(client: TestClient):
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["restaurants"] == 120
    assert data["dishes"] == 3000
    assert data["users"] >= 3


def test_register_login_and_profile_isolation(client: TestClient):
    email = f"user_{uuid.uuid4().hex[:8]}@test.food"
    reg = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "name": "Test User",
            "password": "securepassword123",
            "city": "Mumbai",
            "dietary_preference": "veg",
            "jain_friendly": True,
            "allergies": ["peanuts", "dairy"],
            "default_budget_inr": 650.0,
            "saved_address": "Bandra West, Mumbai",
        },
    )
    assert reg.status_code == 201, reg.text
    token = reg.json()["access_token"]

    login = client.post("/api/auth/login", json={"email": email, "password": "securepassword123"})
    assert login.status_code == 200
    assert login.json()["email"] == email

    bad_login = client.post("/api/auth/login", json={"email": email, "password": "wrongpassword"})
    assert bad_login.status_code == 401

    prof = client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
    assert prof.status_code == 200
    assert prof.json()["city"] == "Mumbai"
    assert prof.json()["jain_friendly"] is True
    assert prof.json()["allergies"] == ["peanuts", "dairy"]


def test_commerce_filters_and_order_lifecycle(client: TestClient):
    token = get_token(client, "demo@genie.food")
    headers = {"Authorization": f"Bearer {token}"}

    # Filter open Bengaluru restaurants
    rests = client.get("/api/restaurants?city=Bengaluru&is_open=true&limit=20").json()
    assert len(rests) > 0
    assert all(r["city"] == "Bengaluru" and r["is_open"] is True for r in rests)
    assert any(r["id"] == "R001" and r["name"] == "Chaat Hub 1" for r in rests)

    # Preview order at R001 (Chaat Hub 1) with D0001 (Mysore Masala Dosa)
    menu = client.get("/api/restaurants/R001/menu", headers=headers).json()
    assert menu["restaurant"]["name"] == "Chaat Hub 1"
    dish = next(d for d in menu["dishes"] if d["id"] == "D0001")
    preview = client.post(
        "/api/orders/preview",
        headers=headers,
        json={"restaurant_id": "R001", "items": [{"dish_id": dish["id"], "quantity": 2}]},
    )
    assert preview.status_code == 200
    p_data = preview.json()
    assert p_data["valid"] is True
    assert p_data["confirmation_id"].startswith("conf_")
    assert p_data["subtotal_inr"] == dish["price_inr"] * 2
    assert p_data["tax_inr"] == round(p_data["subtotal_inr"] * 0.05, 2)

    # Place order
    placed = client.post(
        "/api/orders/place",
        headers=headers,
        json={"confirmation_id": p_data["confirmation_id"]},
    )
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["status"] == "CONFIRMED"

    # Advance lifecycle
    adv = client.post(f"/api/orders/{order['id']}/advance", headers=headers)
    assert adv.status_code == 200
    assert adv.json()["status"] == "PREPARING"


def test_group_cart_permissions(client: TestClient):
    owner_token = get_token(client, "demo@genie.food")
    other_token = get_token(client, "veg@genie.food")

    gc_res = client.post(
        "/api/group-carts",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"restaurant_id": "R001"},
    )
    assert gc_res.status_code == 201
    share_token = gc_res.json()["share_token"]

    # Another user can add a veg item
    menu = client.get("/api/restaurants/R001/menu", headers={"Authorization": f"Bearer {other_token}"}).json()
    veg_dish = next(d for d in menu["dishes"] if d["is_veg"] and d["allergen_info_known"] and not d["allergens"])
    add_res = client.post(
        f"/api/group-carts/{share_token}/items",
        headers={"Authorization": f"Bearer {other_token}"},
        json={"dish_id": veg_dish["id"], "quantity": 1},
    )
    assert add_res.status_code == 200
    assert len(add_res.json()["items"]) == 1

    # Unauthorized user CANNOT checkout group cart
    unauth_checkout = client.post(
        f"/api/group-carts/{share_token}/checkout",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert unauth_checkout.status_code == 403

    # Owner CAN checkout group cart
    owner_checkout = client.post(
        f"/api/group-carts/{share_token}/checkout",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert owner_checkout.status_code == 200
    assert owner_checkout.json()["valid"] is True
