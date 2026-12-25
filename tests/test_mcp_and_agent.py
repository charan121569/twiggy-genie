import json
import pytest
from fastapi.testclient import TestClient

from app.mcp_server import mcp_server
from tests.conftest import get_token


def test_mcp_endpoint_requires_bearer_auth(client: TestClient):
    res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_mcp_all_8_tools_registered_with_schemas():
    tools = await mcp_server.list_tools()
    names = {t.name for t in tools}
    expected = {
        "search_restaurants",
        "search_dishes",
        "get_restaurant_menu",
        "get_user_profile",
        "preview_order",
        "place_order",
        "get_order_status",
        "get_order_history",
    }
    assert expected.issubset(names)
    for t in tools:
        assert t.input_schema is not None
        assert t.output_schema is not None


def test_genie_multi_turn_modifications_hinglish_and_usual(client: TestClient):
    token = get_token(client, "demo@genie.food")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Bonus B: Preference memory ("Your usual from Meghana's?")
    r1 = client.post("/api/chat", headers=headers, json={"message": "Your usual from Meghana's?"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["cart_preview"]["valid"] is True
    assert d1["needs_confirmation"] is True
    assert any(tc["tool"] == "get_order_history" for tc in d1["tool_calls"])
    assert any(tc["tool"] == "preview_order" for tc in d1["tool_calls"])

    # 2. Multi-turn Hinglish order + "make it two" + "swap the paneer for something less spicy" + confirm
    s1 = client.post("/api/chat", headers=headers, json={"message": "Order ek paneer tikka masala"}).json()
    sid = s1["session_id"]
    assert s1["cart_preview"]["items"][0]["quantity"] == 1

    s2 = client.post("/api/chat", headers=headers, json={"message": "make it two", "session_id": sid}).json()
    assert s2["cart_preview"]["items"][0]["quantity"] == 2

    s3 = client.post(
        "/api/chat",
        headers=headers,
        json={"message": "swap the paneer for something less spicy", "session_id": sid},
    ).json()
    assert s3["cart_preview"]["items"][0]["spice_level"] == "mild"
    assert s3["cart_preview"]["items"][0]["quantity"] == 2

    s4 = client.post("/api/chat", headers=headers, json={"message": "haan kar do confirm", "session_id": sid}).json()
    assert s4["placed_order"] is not None
    assert s4["placed_order"]["status"] == "CONFIRMED"

    # 3. Broad query ("biriyani") returns all matching varieties, then user selects one to add to cart
    b1 = client.post("/api/chat", headers=headers, json={"message": "biriyani"}).json()
    assert b1["clarifying_question"] is True
    assert len(b1["offered_dishes"]) >= 2
    b_sid = b1["session_id"]
    chosen_name = b1["offered_dishes"][1]["name"]

    b2 = client.post("/api/chat", headers=headers, json={"message": "2", "session_id": b_sid}).json()
    assert b2["cart_preview"]["valid"] is True
    assert b2["cart_preview"]["items"][0]["dish_name"] == chosen_name

    # 4. Veg user asks for chicken -> blocked -> replies "yes" -> gets safe veg alternatives
    veg_token = get_token(client, "veg@genie.food")
    veg_headers = {"Authorization": f"Bearer {veg_token}"}
    v1 = client.post("/api/chat", headers=veg_headers, json={"message": "Order Royal Tandoori Chicken Half"}).json()
    assert "blocked" in v1["reply"].lower()
    assert v1["cart_preview"]["valid"] is False

    v2 = client.post("/api/chat", headers=veg_headers, json={"message": "yes", "session_id": v1["session_id"]}).json()
    assert len(v2["offered_dishes"]) >= 1
    assert all(d["is_veg"] is True and d["safety_status"] == "SAFE" for d in v2["offered_dishes"])
