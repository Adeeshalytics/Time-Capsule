"""Building the API from the environment."""

import os
from typing import Any

import redis
from fastapi import FastAPI
from prometheus_client import start_http_server
from psycopg_pool import ConnectionPool

from capsule.api.app import Services, create_app
from capsule.api.auth import KeycloakTokens, LocalTokens, Tokens
from capsule.api.limits import Limiter, MemoryLimiter, RedisLimiter
from capsule.database import app_url, database_url
from capsule.definitions import load
from capsule.privacy.masking import mask_logs
from capsule.receipts import StoredValues, Values
from capsule.settings import (
    Keys,
    context_file,
    embedder,
    generated_folder,
    notice_hosts,
    screen_folder,
)
from capsule.tracing import start_exporting


def local_tokens(keys: Keys) -> LocalTokens:
    return LocalTokens.from_secret(keys.signer.key.private_bytes_raw())


def tokens_from_environment(keys: Keys) -> Tokens:
    if issuer := os.environ.get("CAPSULE_ISSUER"):
        return KeycloakTokens.at(issuer, os.environ.get("CAPSULE_ISSUER_KEYS"))
    return local_tokens(keys)


def limiter_from_environment() -> Limiter:
    per_minute = int(os.environ.get("CAPSULE_REQUESTS_PER_MINUTE", "600"))
    if url := os.environ.get("CAPSULE_REDIS_URL"):
        client: Any = redis.Redis.from_url(url, socket_timeout=2)
        return RedisLimiter(client, per_minute)
    return MemoryLimiter(per_minute)


def app_from_environment() -> FastAPI:
    start_exporting("context-api")
    keys, context = Keys.load(), load(context_file())
    mask_logs(context.personal_data)
    if port := os.environ.get("CAPSULE_METRICS_PORT"):
        # On a port of its own, so it is never public by accident.
        start_http_server(int(port))

    values: Values = StoredValues()
    if os.environ.get("CAPSULE_SERVE_FROM") == "feast":
        from capsule.features.feast import FeastValues

        values = FeastValues.open(database_url(), context, generated_folder())

    pool: ConnectionPool[Any] = ConnectionPool(
        app_url(), min_size=1, max_size=10, timeout=5, open=False
    )
    services = Services(
        pool=pool,
        context=context,
        values=values,
        signer=keys.signer,
        tokens=tokens_from_environment(keys),
        limiter=limiter_from_environment(),
        embedder=embedder(),
        notice_hosts=notice_hosts(),
        screen=screen_folder(),
    )
    return create_app(services)
