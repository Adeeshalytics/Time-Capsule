"""Real Keycloak tokens and a real shared rate limit."""

import json
import os
import urllib.parse
import urllib.request
from dataclasses import replace
from uuid import uuid4

import pytest
import redis
from fastapi.testclient import TestClient

from capsule.api.app import Services, create_app
from capsule.api.auth import KeycloakTokens
from capsule.api.limits import RedisLimiter
from tests.api.conftest import services  # noqa: F401

pytestmark = [pytest.mark.database, pytest.mark.kafka]

KEYCLOAK = os.environ.get("CAPSULE_KEYCLOAK_URL", "http://127.0.0.1:8086")
REDIS = os.environ.get("CAPSULE_REDIS_URL", "redis://127.0.0.1:6380")
ISSUER = f"{KEYCLOAK}/realms/time-capsule"
BODY = {"case_id": "case-1", "step": "triage", "customer_id": "c1"}


def token(client_id: str) -> str:
    form = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": f"{client_id}-local-only",
    }
    data = urllib.parse.urlencode(form).encode()
    url = f"{ISSUER}/protocol/openid-connect/token"
    with urllib.request.urlopen(url, data, timeout=20) as response:
        return str(json.load(response)["access_token"])


def headers(client_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(client_id)}", "Idempotency-Key": uuid4().hex}


def test_keycloak_callers_get_only_their_scopes(services: Services) -> None:  # noqa: F811
    limiter = RedisLimiter(redis.Redis.from_url(REDIS), per_minute=1000)
    app = create_app(replace(services, tokens=KeycloakTokens.at(ISSUER), limiter=limiter))
    with TestClient(app) as client:
        assert client.post("/v1/context", json=BODY, headers=headers("fraud-agent")).is_success
        refused = client.post("/v1/context", json=BODY, headers=headers("auditor"))
        assert refused.status_code == 403


def test_two_api_processes_share_one_limit() -> None:
    caller = f"caller-{uuid4().hex}"
    first, second = (
        RedisLimiter(redis.Redis.from_url(REDIS), per_minute=3, clock=lambda: 90.0)
        for _ in range(2)
    )
    for limiter in (first, second, first):
        limiter.check(caller)
    with pytest.raises(Exception, match="Too many requests"):
        second.check(caller)
