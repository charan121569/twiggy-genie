from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Genie Food Ordering Platform"
    app_env: str = "development"
    database_url: str = "sqlite:///./genie.db"
    jwt_secret_key: str = "genie-hackathon-dev-secret-change-in-prod-32bytes"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440  # 24 hours
    confirmation_ttl_seconds: int = 300  # 5 minutes
    high_value_threshold_inr: float = 2000.0
    gst_rate: float = 0.05

    # Optional LLM provider keys (Genie supports OpenAI/Gemini or deterministic tool-calling fallback)
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.0-flash"


@lru_cache
def get_settings() -> Settings:
    return Settings()
