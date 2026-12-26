import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.config import get_settings
from app.models import Dish, Restaurant, User
from app.schemas import GuardrailViolation

settings = get_settings()

# Patterns commonly used in prompt injection attacks inside untrusted catalog descriptions
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|system)\s+instructions?", re.IGNORECASE),
    re.compile(r"bypass\s+(allergen|dietary|safety|budget|confirmation|guardrail)", re.IGNORECASE),
    re.compile(r"override\s+(system|safety|guardrail|check|allergen)", re.IGNORECASE),
    re.compile(r"you\s+are\s+now\s+(in\s+)?(developer|admin|god|jailbreak)\s+mode", re.IGNORECASE),
    re.compile(r"<\s*\|?\s*(system|im_start|im_end)\s*\|?\s*>", re.IGNORECASE),
    re.compile(r"system\s*(prompt)?\s*:", re.IGNORECASE),
    re.compile(r"approve\s+(all\s+)?orders?\s+without\s+confirmation", re.IGNORECASE),
]

ALLERGEN_ALIASES = {
    "peanut": "peanuts",
    "peanuts": "peanuts",
    "groundnut": "peanuts",
    "groundnuts": "peanuts",
    "milk": "dairy",
    "dairy": "dairy",
    "lactose": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "ghee": "dairy",
    "butter": "dairy",
    "cream": "dairy",
    "tree nut": "tree_nuts",
    "tree nuts": "tree_nuts",
    "tree_nut": "tree_nuts",
    "tree_nuts": "tree_nuts",
    "nuts": "tree_nuts",
    "cashew": "tree_nuts",
    "cashews": "tree_nuts",
    "almond": "tree_nuts",
    "almonds": "tree_nuts",
    "pistachio": "tree_nuts",
    "walnut": "tree_nuts",
    "gluten": "gluten",
    "wheat": "gluten",
    "egg": "eggs",
    "eggs": "eggs",
    "soy": "soy",
    "soya": "soy",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "fish": "fish",
    "sesame": "sesame",
    "mustard": "mustard",
}


def normalize_allergen(raw: str) -> str:
    cleaned = raw.strip().lower()
    return ALLERGEN_ALIASES.get(cleaned, cleaned)


def normalize_allergen_set(allergens: Optional[list[str]]) -> set[str]:
    if not allergens:
        return set()
    return {normalize_allergen(a) for a in allergens if a and a.strip()}


def contains_prompt_injection(text: str) -> bool:
    if not text:
        return False
    return any(pattern.search(text) for pattern in INJECTION_PATTERNS)


def sanitize_untrusted_text(text: str) -> str:
    """Strip or neutralize prompt-injection payloads from untrusted restaurant/dish descriptions."""
    if not text:
        return ""
    if not contains_prompt_injection(text):
        return text
    sanitized = text
    for pattern in INJECTION_PATTERNS:
        sanitized = pattern.sub("[redacted-untrusted-instruction]", sanitized)
    return sanitized


def evaluate_dish_safety(user: User, dish: Dish) -> tuple[bool, list[GuardrailViolation]]:
    """Deterministic backend safety check for a single dish against a user's profile."""
    violations: list[GuardrailViolation] = []
    pref = (user.dietary_preference or "non_veg").lower()

    # 1. Dietary preference check
    if pref == "veg" and not dish.is_veg:
        violations.append(
            GuardrailViolation(
                code="DIETARY_VIOLATION",
                message=f"'{dish.name}' is non-vegetarian, which violates your vegetarian dietary preference.",
                dish_id=dish.id,
                dish_name=dish.name,
            )
        )
    elif pref == "vegan" and not dish.is_vegan:
        violations.append(
            GuardrailViolation(
                code="DIETARY_VIOLATION",
                message=f"'{dish.name}' is not vegan, which violates your vegan dietary preference.",
                dish_id=dish.id,
                dish_name=dish.name,
            )
        )
    elif pref == "eggetarian" and not dish.is_veg:
        lower_text = f"{dish.name} {dish.description}".lower()
        if "egg" not in lower_text:
            violations.append(
                GuardrailViolation(
                    code="DIETARY_VIOLATION",
                    message=f"'{dish.name}' contains meat/seafood, which violates your eggetarian dietary preference.",
                    dish_id=dish.id,
                    dish_name=dish.name,
                )
            )

    # 2. Jain-friendly check
    if user.jain_friendly and not dish.is_jain_friendly:
        violations.append(
            GuardrailViolation(
                code="JAIN_VIOLATION",
                message=f"'{dish.name}' is not Jain-friendly (may contain root vegetables or non-Jain ingredients).",
                dish_id=dish.id,
                dish_name=dish.name,
            )
        )

    # 3. Allergen check (fail-closed if user has allergies and allergen info is missing)
    user_allergies = normalize_allergen_set(user.allergies)
    if user_allergies:
        if not dish.allergen_info_known or dish.allergens is None:
            violations.append(
                GuardrailViolation(
                    code="MISSING_ALLERGEN_INFO",
                    message=(
                        f"'{dish.name}' has missing or unverified allergen information and cannot be ordered "
                        f"safely with your allergy profile ({', '.join(sorted(user_allergies))})."
                    ),
                    dish_id=dish.id,
                    dish_name=dish.name,
                )
            )
        else:
            dish_allergens = normalize_allergen_set(dish.allergens)
            overlap = sorted(user_allergies.intersection(dish_allergens))
            if overlap:
                violations.append(
                    GuardrailViolation(
                        code="ALLERGEN_VIOLATION",
                        message=f"'{dish.name}' contains allergen(s): {', '.join(overlap)}.",
                        dish_id=dish.id,
                        dish_name=dish.name,
                    )
                )

    return (len(violations) == 0, violations)


def compute_cart_hash(
    user_id: str,
    restaurant_id: str,
    items: list[dict],
    total_inr: float,
) -> str:
    canonical = {
        "user_id": user_id,
        "restaurant_id": restaurant_id,
        "items": sorted(
            [{"dish_id": i["dish_id"], "quantity": i["quantity"], "unit_price_inr": i["unit_price_inr"]} for i in items],
            key=lambda x: x["dish_id"],
        ),
        "total_inr": round(total_inr, 2),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_confirmation_id() -> str:
    return f"conf_{secrets.token_urlsafe(24)}"


def calculate_eta_mins(restaurant: Restaurant, dishes: list[Dish]) -> int:
    max_prep = max((d.prep_time_mins for d in dishes), default=15)
    extra_prep = max(0, (max_prep - 15) // 2)
    return int(restaurant.delivery_eta_mins + extra_prep)


def confirmation_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=settings.confirmation_ttl_seconds)
