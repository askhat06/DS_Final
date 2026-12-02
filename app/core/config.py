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


@lru_cache
def get_settings() -> Settings:
    return Settings()
