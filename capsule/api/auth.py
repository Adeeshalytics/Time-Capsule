"""OAuth2 access tokens, from Keycloak or from the local issuer used without it."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Request

from capsule.api.errors import Problem

AUDIENCE = "time-capsule"
SCOPES = (
    "context:read",
    "decisions:write",
    "receipts:read",
    "replays:run",
    "reviews:write",
    "quarantine:read",
    "notices:write",
)


@dataclass(frozen=True)
class Caller:
    name: str
    scopes: frozenset[str]


class Tokens(Protocol):
    def read(self, token: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class KeycloakTokens:
    issuer: str
    keys: jwt.PyJWKClient

    @classmethod
    def at(cls, issuer: str, keys_url: str | None = None) -> "KeycloakTokens":
        url = keys_url or f"{issuer}/protocol/openid-connect/certs"
        return cls(issuer, jwt.PyJWKClient(url, cache_keys=True, timeout=5))

    def read(self, token: str) -> dict[str, Any]:
        return _decode(token, self.keys.get_signing_key_from_jwt(token).key, ["RS256"], self.issuer)


@dataclass(frozen=True)
class LocalTokens:
    """Issues and reads tokens with one local key, for running without Keycloak."""

    key: Ed25519PrivateKey
    issuer: str = "time-capsule-local"

    @classmethod
    def from_secret(cls, secret: bytes) -> "LocalTokens":
        """Derive the token key, so a token can never double as a receipt signature."""
        seed = hashlib.sha256(b"time-capsule/tokens/v1:" + secret).digest()
        return cls(Ed25519PrivateKey.from_private_bytes(seed))

    def issue(self, caller: str, scopes: list[str], lasting: timedelta) -> str:
        now = datetime.now(UTC)
        claims = {
            "iss": self.issuer,
            "aud": AUDIENCE,
            "azp": caller,
            "scope": " ".join(scopes),
            "iat": now,
            "exp": now + lasting,
        }
        return jwt.encode(claims, self.key, algorithm="EdDSA")

    def read(self, token: str) -> dict[str, Any]:
        return _decode(token, self.key.public_key(), ["EdDSA"], self.issuer)


def _decode(token: str, key: Any, algorithms: list[str], issuer: str) -> dict[str, Any]:
    claims: dict[str, Any] = jwt.decode(
        token,
        key,
        algorithms=algorithms,
        audience=AUDIENCE,
        issuer=issuer,
        leeway=5,
        options={"require": ["exp", "iat", "iss", "aud", "azp"]},
    )
    return claims


def needs(scope: str) -> Callable[[Request], Caller]:
    """A dependency that lets a request through only with this scope."""
    assert scope in SCOPES

    def check(request: Request) -> Caller:
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        if kind.lower() != "bearer" or not token:
            raise Problem(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
        try:
            claims = request.app.state.services.tokens.read(token)
        except jwt.PyJWKClientConnectionError as error:
            raise Problem(503, "Sign-in keys are not available") from error
        except jwt.PyJWTError as error:
            raise Problem(
                401,
                "The access token is not valid",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            ) from error
        caller = Caller(str(claims["azp"]), frozenset(str(claims.get("scope", "")).split()))
        request.app.state.services.limiter.check(caller.name)
        if scope not in caller.scopes:
            raise Problem(403, f"This needs the scope {scope}")
        return caller

    return check
