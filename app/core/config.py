from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://bus:bus@localhost:5432/bus"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_ttl_minutes: int = 60

    # booking core
    hold_ttl_minutes: int = 10
    max_seats_per_booking: int = 6
    db_pool_size: int = 20
    db_max_overflow: int = 30

    # catalog search (FR-4): Redis cache-aside, PA/EL. No REDIS_URL = cache off.
    redis_url: str | None = None
    search_cache_ttl_seconds: int = 5
    search_page_size: int = 20
    search_timezone: str = "Asia/Almaty"

    # payments (FR-7): simulated gateway. One attempt is capped by the timeout; the whole
    # retry budget (attempts x timeout + backoff) must stay well below
    # payment_reconcile_after_seconds, so the reconciler never races a live request.
    payment_gateway_url: str = "http://localhost:8090"
    payment_gateway_timeout_seconds: float = 2.0
    payment_gateway_max_attempts: int = 3
    payment_gateway_backoff_seconds: float = 0.2
    payment_reconcile_after_seconds: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
