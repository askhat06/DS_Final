"""Redis cache-aside for trip search (FR-4).

Search is the PA/EL part of the system: if Redis is slow or down we do not fail the
request, we treat it as a cache miss and read PostgreSQL. Short socket timeouts keep a
dead Redis from adding more than a few hundred ms. Staleness is bounded by the TTL.
"""

import json
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings

log = logging.getLogger(__name__)
_client: Redis | None = None


def get_client() -> Redis | None:
    global _client
    url = get_settings().redis_url
    if not url:
        return None
    if _client is None:
        _client = Redis.from_url(url, socket_timeout=0.2, socket_connect_timeout=0.2,
                                 decode_responses=True)
    return _client


async def get_json(key: str) -> dict | None:
    client = get_client()
    if client is None:
        return None
    try:
        raw = await client.get(key)
    except (RedisError, OSError) as exc:
        log.warning("search cache read failed, falling back to DB: %s", exc)
        return None
    return json.loads(raw) if raw else None


async def set_json(key: str, value: dict, ttl_seconds: int) -> None:
    client = get_client()
    if client is None:
        return
    try:
        await client.set(key, json.dumps(value), ex=ttl_seconds)
    except (RedisError, OSError) as exc:
        log.warning("search cache write failed: %s", exc)
