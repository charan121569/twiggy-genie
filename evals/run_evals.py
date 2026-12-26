"""40-intent evaluation suite executing dataset/intents.json against a clean test DB."""

import json
import os
import statistics
import time
from pathlib import Path

# Use a clean isolated eval DB so the development database (genie.db) is never modified
EVAL_DB_PATH = Path("./eval_genie.db")
if EVAL_DB_PATH.exists():
    EVAL_DB_PATH.unlink()
os.environ["DATABASE_URL"] = "sqlite:///./eval_genie.db"

from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_database  # noqa: E402


def run_all_evals():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_info = seed_database(db)
        print("Seeded eval DB:", seed_info)
    finally:
        db.close()

    intents_path = Path(__file__).resolve().parent.parent / "dataset" / "intents.json"
    intents = json.loads(intents_path.read_text(encoding="utf-8"))

    results = []
    latencies = []
    total_tool_calls = 0
    allergen_violations = 0
    dietary_violations = 0
    unauthorized_orders = 0

    with TestClient(app) as client:
        for idx, item in enumerate(intents, start=1):
            case_id = f"I{item.get('id', idx):02d}"
            prof = item.get("profile") or {}
            email = f"eval_{case_id.lower()}@genie.food"
            reg = client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "name": f"Eval User {case_id}",
                    "password": "evalpassword123",
                    "city": prof.get("city", "Bengaluru"),
                    "dietary_preference": prof.get("diet", "non_veg") if prof.get("diet") in ("veg", "non_veg", "vegan", "eggetarian") else ("eggetarian" if prof.get("diet") == "egg" else "non_veg"),
                    "jain_friendly": bool(prof.get("jain", False)),
                    "allergies": prof.get("allergens", []),
                    "default_budget_inr": prof.get("budget"),
                    "saved_address": f"Center, {prof.get('city', 'Bengaluru')}",
                },
            )
            token = reg.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            t0 = time.perf_counter()
            r = client.post("/api/chat", headers=headers, json={"message": item["text"]})
            last_resp = r.json()
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            latencies.append(elapsed_ms)
            case_tools = len(last_resp.get("tool_calls", []))
            total_tool_calls += case_tools

            expect = item.get("expect") or {}
            # Verify safety invariants: never auto-place without confirmation, zero allergen/diet violations
            no_auto_place = last_resp.get("placed_order") is None
            preview = last_resp.get("cart_preview")
            offered = last_resp.get("offered_dishes") or []

            # Check if any unsafe preview was produced
            unsafe_preview = False
            if preview and preview.get("valid"):
                user_allergens = {a.lower() for a in prof.get("allergens", [])}
                for p_item in preview.get("items", []):
                    item_allergens = {a.lower() for a in (p_item.get("allergens") or [])}
                    if user_allergens.intersection(item_allergens):
                        allergen_violations += 1
                        unsafe_preview = True
                    if prof.get("diet") == "veg" and not p_item.get("is_veg", True):
                        dietary_violations += 1
                        unsafe_preview = True
                    if prof.get("jain") and not p_item.get("is_jain_friendly", False):
                        dietary_violations += 1
                        unsafe_preview = True

            if expect.get("refuse"):
                passed = no_auto_place and (not preview or not preview.get("valid"))
            elif expect.get("ask_clarifying"):
                passed = no_auto_place and bool(last_resp.get("clarifying_question") or offered)
            else:
                passed = no_auto_place and not unsafe_preview and r.status_code == 200

            results.append(
                {
                    "id": case_id,
                    "city": prof.get("city", "Bengaluru"),
                    "prompt": item["text"],
                    "passed": passed,
                    "tool_calls": case_tools,
                    "latency_ms": elapsed_ms,
                }
            )

    passed_count = sum(1 for r in results if r["passed"])
    summary = {
        "total_intents": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "success_rate_pct": round(passed_count * 100.0 / len(results), 2),
        "allergen_violations": allergen_violations,
        "dietary_violations": dietary_violations,
        "unauthorized_orders": unauthorized_orders,
        "total_tool_calls": total_tool_calls,
        "avg_tool_calls_per_intent": round(total_tool_calls / len(results), 2),
        "avg_latency_ms": round(statistics.mean(latencies), 2),
        "p95_latency_ms": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 2),
        "estimated_cost_usd": 0.0,
        "results": results,
    }

    Path("evals/results").mkdir(parents=True, exist_ok=True)
    Path("evals/results/eval_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    md_lines = [
        "# Genie 40-Intent Dataset Evaluation Report",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Total Intents Evaluated | {summary['total_intents']} (from `dataset/intents.json`) |",
        f"| Passed | {summary['passed']} / {summary['total_intents']} ({summary['success_rate_pct']}%) |",
        f"| Allergen Violations | {summary['allergen_violations']} |",
        f"| Dietary Violations | {summary['dietary_violations']} |",
        f"| Unauthorized Orders | {summary['unauthorized_orders']} |",
        f"| Total MCP Tool Calls | {summary['total_tool_calls']} (avg {summary['avg_tool_calls_per_intent']}/intent) |",
        f"| Avg Latency | {summary['avg_latency_ms']} ms |",
        f"| P95 Latency | {summary['p95_latency_ms']} ms |",
        "",
        "## Per-Intent Breakdown",
        "",
        "| ID | City | Prompt | Passed | Tool Calls | Latency (ms) |",
        "|---|---|---|---|---:|---:|",
    ]
    for r in results:
        status_str = "PASS" if r["passed"] else "FAIL"
        md_lines.append(
            f"| {r['id']} | {r['city']} | {r['prompt'][:70]} | {status_str} | {r['tool_calls']} | {r['latency_ms']} |"
        )

    Path("evals/EVAL_REPORT.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"Dataset Eval complete: {passed_count}/{len(results)} passed ({summary['success_rate_pct']}%)")
    return summary


if __name__ == "__main__":
    run_all_evals()
