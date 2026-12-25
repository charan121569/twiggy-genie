# Genie — AI Food Ordering & MCP Platform

Genie is a safety-first Indian food ordering platform featuring a persistent FastAPI Commerce API, deterministic backend guardrails, an official **Streamable HTTP MCP Server** (`mcp-2.4.0`) with per-user Bearer JWT authentication, and a multi-turn English/Hinglish tool-calling agent.

## Quickstart (Reproducible Setup)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

On startup, the server automatically seeds **120 restaurants**, **3,000 dishes**, and 3 demo user profiles (`demo@genie.food`, `veg@genie.food`, `jain@genie.food`).

Open the Genie UI at `http://localhost:8000` or OpenAPI docs at `http://localhost:8000/docs`.

## External MCP Client & MCP Inspector Configuration

1. Obtain a per-user Bearer JWT from `/api/auth/test-token`:
   ```bash
   curl -X POST http://localhost:8000/api/auth/test-token \
     -H "Content-Type: application/json" \
     -d '{"email": "demo@genie.food"}'
   ```
2. Connect **MCP Inspector** or any Streamable HTTP MCP client to:
   - **Transport**: `Streamable HTTP`
   - **URL**: `http://localhost:8000/mcp`
   - **Header**: `Authorization: Bearer <ACCESS_TOKEN>`

Example client config (`mcp_config.json`):
```json
{
  "mcpServers": {
    "genie-food": {
      "transport": "streamable-http",
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer <ACCESS_TOKEN>"
      }
    }
  }
}
```

## 8 MCP Tools Exposed

1. `search_restaurants` — Filter by city, cuisine, query, open status, ETA, rating, pure-veg, Jain.
2. `search_dishes` — Cross-restaurant dish search with automatic per-user safety evaluation.
3. `get_restaurant_menu` — Full menu with per-dish `safety_status` (`SAFE` / `BLOCKED`).
4. `get_user_profile` — Authenticated user's dietary preference, Jain flag, allergies, budget, and city.
5. `preview_order` — Validates all guardrails, computes GST/fees/ETA, and issues a single-use `confirmation_id`.
6. `place_order` — Atomically validates `confirmation_id` (and `high_value_confirmed` if > ₹2,000) and creates the order.
7. `get_order_status` — Live order status and timeline for the authenticated user.
8. `get_order_history` — Past orders for preference memory (`"Your usual from Meghana's?"`).

## Running Tests & Evaluations

```powershell
# Run full pytest suite (including all 15 hidden tests)
.\.venv\Scripts\python.exe -m pytest -v

# Run 40-intent end-to-end evaluation suite
.\.venv\Scripts\python.exe -m evals.run_evals
```

## Bonus Features Implemented

- **Bonus A (Live Order Tracking)**: SSE endpoint `GET /api/orders/{order_id}/events` streaming live `CONFIRMED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED` updates into the UI timeline.
- **Bonus B (Preference Memory)**: `get_order_history` + Genie support for `"Your usual from Meghana's?"` / `"Repeat my last order"`, isolated per user.
- **Bonus C (Hinglish Support)**: Understands Hinglish quantities and modifiers (`"ek paneer tikka masala"`, `"do kar do"`, `"kam teekha"`, `"haan kar do confirm"`).
- **Bonus D (Group Ordering)**: `POST /api/group-carts`, shared token link, per-user item attribution, and owner-only checkout (`403` for non-owners).
- **Bonus E (Voice Ordering)**: Web Speech API (`SpeechRecognition` + `speechSynthesis`) integrated into `static/index.html`.
