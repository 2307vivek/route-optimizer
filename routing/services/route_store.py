"""Redis-backed storage for computed route plans.

A plan is stored under three keys:

    route:req:{cache_key}   request index -> plan id        (plan TTL)
    route:plan:{plan_id}    full plan JSON                  (plan TTL)
    route:meta:{plan_id}    labels + expiry metadata        (plan TTL + grace)

The meta record outlives the plan by a grace period so that an old map link
can explain that the plan expired instead of returning a bare 404.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

import redis
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

REQUEST_PREFIX = "route:req:"
PLAN_PREFIX = "route:plan:"
META_PREFIX = "route:meta:"

DEFAULT_TTL_DAYS = 30
DEFAULT_GRACE_DAYS = 7

_client: redis.Redis | None = None


class RouteStoreError(RuntimeError):
    """The Redis route plan store is unreachable or returned invalid data."""


def get_redis() -> redis.Redis:
    """Return the process-wide Redis client, creating it on first use."""
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=getattr(settings, "REDIS_CONNECT_TIMEOUT_SECONDS", 2),
            socket_timeout=getattr(settings, "REDIS_SOCKET_TIMEOUT_SECONDS", 5),
            health_check_interval=30,
        )
    return _client


def reset_redis_client() -> None:
    """Drop the cached client. Used by tests and after configuration changes."""
    global _client
    if _client is not None:
        try:
            _client.close()
        finally:
            _client = None


def plan_ttl_seconds() -> int:
    days = int(getattr(settings, "ROUTE_CACHE_TTL_DAYS", DEFAULT_TTL_DAYS))
    return max(1, days) * 86400


def meta_ttl_seconds() -> int:
    grace = int(getattr(settings, "ROUTE_EXPIRED_GRACE_DAYS", DEFAULT_GRACE_DAYS))
    return plan_ttl_seconds() + max(0, grace) * 86400


def request_key(cache_key: str) -> str:
    return f"{REQUEST_PREFIX}{cache_key}"


def plan_key(plan_id: str | uuid.UUID) -> str:
    return f"{PLAN_PREFIX}{plan_id}"


def meta_key(plan_id: str | uuid.UUID) -> str:
    return f"{META_PREFIX}{plan_id}"


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except redis.RedisError as exc:
        raise RouteStoreError(f"Redis route plan store is unavailable: {exc}") from exc


def get_plan_id(cache_key: str) -> str | None:
    value = _call(get_redis().get, request_key(cache_key))
    return value or None


def set_request_index(cache_key: str, plan_id: str | uuid.UUID, *, replace: bool) -> bool:
    """Point a request key at a plan. `replace=False` uses SET NX."""
    client = get_redis()
    key = request_key(cache_key)
    value = str(plan_id)
    ttl = plan_ttl_seconds()
    if replace:
        _call(client.set, key, value, ex=ttl)
        return True
    return bool(_call(client.set, key, value, nx=True, ex=ttl))


def delete_request_index(cache_key: str) -> None:
    _call(get_redis().delete, request_key(cache_key))


def get_plan(plan_id: str | uuid.UUID) -> dict | None:
    raw = _call(get_redis().get, plan_key(plan_id))
    if raw is None:
        return None
    try:
        plan = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("Discarding corrupt stored plan %s", plan_id)
        _call(get_redis().delete, plan_key(plan_id))
        return None
    if not isinstance(plan, dict):
        logger.warning("Discarding invalid stored plan %s", plan_id)
        _call(get_redis().delete, plan_key(plan_id))
        return None
    return plan


def get_meta(plan_id: str | uuid.UUID) -> dict | None:
    raw = _call(get_redis().get, meta_key(plan_id))
    if raw is None:
        return None
    try:
        meta = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("Discarding corrupt plan meta %s", plan_id)
        return None
    return meta if isinstance(meta, dict) else None


def store_plan(plan: dict, cache_key: str) -> dict:
    """Persist a plan plus its meta record, resetting both TTLs."""
    plan_id = str(plan["id"])
    now = timezone.now()
    expires_at = now + timedelta(seconds=plan_ttl_seconds())

    plan.setdefault("meta", {})["expires_at"] = expires_at.isoformat()
    resolved = plan.get("resolved", {})
    meta = {
        "cache_key": cache_key,
        "start_label": resolved.get("start", {}).get("label", ""),
        "finish_label": resolved.get("finish", {}).get("label", ""),
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
    }

    client = get_redis()
    try:
        pipe = client.pipeline()
        pipe.set(
            plan_key(plan_id),
            json.dumps(plan, separators=(",", ":"), ensure_ascii=False),
            ex=plan_ttl_seconds(),
        )
        pipe.set(
            meta_key(plan_id),
            json.dumps(meta, separators=(",", ":"), ensure_ascii=False),
            ex=meta_ttl_seconds(),
        )
        pipe.execute()
    except redis.RedisError as exc:
        raise RouteStoreError(f"Redis route plan store is unavailable: {exc}") from exc
    return meta


def discard_plan(plan_id: str | uuid.UUID) -> None:
    _call(get_redis().delete, plan_key(plan_id), meta_key(plan_id))


def expiry_datetime(meta: dict) -> datetime | None:
    raw = meta.get("expires_at")
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value, dt_timezone.utc)
    return value


def meta_is_expired(meta: dict) -> bool:
    expires_at = expiry_datetime(meta)
    if expires_at is None:
        return True
    return timezone.now() >= expires_at


def expiry_label(meta: dict) -> str:
    expires_at = expiry_datetime(meta)
    if expires_at is None:
        return "an unknown date"
    return timezone.localtime(expires_at).strftime("%Y-%m-%d %H:%M %Z")


def ping() -> bool:
    _call(get_redis().ping)
    return True
