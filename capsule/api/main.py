"""Building the API from the environment."""

import os
from typing import Any

import redis
from fastapi import FastAPI
from psycopg_pool import ConnectionPool

from capsule.api.app import Services, create_app
from capsule.api.auth import KeycloakTokens, LocalTokens, Tokens
from capsule.api.limits import Limiter, MemoryLimiter, RedisLimiter
from capsule.database import app_url, database_url
from capsule.definitions import load
from capsule.privacy.masking import mask_logs
from capsule.receipts import StoredValues, Values
from capsule.settings import Keys, context_file, embedder, generated_folder
from capsule.tracing import start_exporting


def local_tokens(keys: Keys) -> LocalTokens:
    return LocalTokens.from_secret(keys.signer.key.private_bytes_raw())


def app_from_environment() -> FastAPI:
    start_exporting("context-api")
    keys, context = Keys.load(), load(context_file())
    mask_logs(context.personal_data)

    tokens: Tokens = local_tokens(keys)
    if issuer := os.environ.get("CAPSULE_ISSUER"):
        tokens = KeycloakTokens.at(issuer, os.environ.get("CAPSULE_ISSUER_KEYS"))

    per_minute = int(os.environ.get("CAPSULE_REQUESTS_PER_MINUTE", "600"))
    limiter: Limiter = MemoryLimiter(per_minute)
    if url := os.environ.get("CAPSULE_REDIS_URL"):
        client: Any = redis.Redis.from_url(url, socket_timeout=2)
        limiter = RedisLimiter(client, per_minute)

    values: Values = StoredValues()
    if os.environ.get("CAPSULE_SERVE_FROM") == "feast":
        from capsule.features.feast import FeastValues

        values = FeastValues.open(database_url(), context, generated_folder())

    pool: ConnectionPool[Any] = ConnectionPool(
        app_url(), min_size=1, max_size=10, timeout=5, open=False
    )
    return create_app(Services(pool, context, values, keys.signer, tokens, limiter, embedder()))
