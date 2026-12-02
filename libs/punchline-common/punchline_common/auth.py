"""JWT verification and FastAPI auth dependencies.

Tokens are RS256 JWTs signed by auth-service. Other services verify them locally
with the public key from auth-service's JWKS endpoint (fetched once, then cached).

Roles: player (guests, registered users, AI players), admin, service.
"""

import asyncio
import logging
import time
from typing import Any, Protocol

import httpx
import jwt
from fastapi import Depends, Request
from pydantic import BaseModel

from .errors import ApiError

log = logging.getLogger(__name__)

ROLE_PLAYER = "player"
ROLE_ADMIN = "admin"
ROLE_SERVICE = "service"


class CurrentUser(BaseModel):
    id: str
    nickname: str
    role: str
    is_guest: bool = False
    is_ai: bool = False


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> dict[str, Any]: ...


def _decode(token: str, key: Any, issuer: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        issuer=issuer,
        options={"require": ["exp", "iat", "sub", "iss"]},
    )


class StaticKeyVerifier:
    """Verifies with a known public key (auth-service itself, and tests)."""

    def __init__(self, public_key: Any, issuer: str):
        self.public_key = public_key
        self.issuer = issuer

    async def verify(self, token: str) -> dict[str, Any]:
        return _decode(token, self.public_key, self.issuer)


class JWKSVerifier:
    """Fetches auth-service's JWKS lazily and caches the keys for `ttl` seconds."""

    def __init__(self, jwks_url: str, issuer: str, ttl: float = 300.0):
        self.jwks_url = jwks_url
        self.issuer = issuer
        self.ttl = ttl
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()

    async def _refresh(self) -> None:
        async with self._lock:
            if time.monotonic() - self._fetched_at < 5 and self._keys:
                return  # another request just refreshed
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(self.jwks_url)
                resp.raise_for_status()
            keys = {}
            for jwk in resp.json().get("keys", []):
                keys[jwk.get("kid", "")] = jwt.PyJWK(jwk).key
            self._keys = keys
            self._fetched_at = time.monotonic()

    async def _key_for(self, kid: str) -> Any:
        stale = time.monotonic() - self._fetched_at > self.ttl
        if stale or kid not in self._keys:
            try:
                await self._refresh()
            except httpx.HTTPError as exc:
                log.warning("could not fetch JWKS from %s: %s", self.jwks_url, exc)
                if kid not in self._keys:
                    raise ApiError(503, "AUTH_UNAVAILABLE", "Token keys are not available yet.") from exc
        if kid not in self._keys:
            raise jwt.InvalidTokenError("unknown key id")
        return self._keys[kid]

    async def verify(self, token: str) -> dict[str, Any]:
        kid = jwt.get_unverified_header(token).get("kid", "")
        return _decode(token, await self._key_for(kid), self.issuer)


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


async def user_from_token(verifier: TokenVerifier, token: str) -> CurrentUser:
    try:
        claims = await verifier.verify(token)
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(401, "TOKEN_EXPIRED", "Your session has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise ApiError(401, "INVALID_TOKEN", "The token is not valid.") from exc
    if claims.get("typ", "access") != "access":
        raise ApiError(401, "INVALID_TOKEN", "Use an access token.")
    return CurrentUser(
        id=claims["sub"],
        nickname=claims.get("nickname", claims["sub"]),
        role=claims.get("role", ROLE_PLAYER),
        is_guest=bool(claims.get("is_guest", False)),
        is_ai=bool(claims.get("is_ai", False)),
    )


async def get_current_user(request: Request) -> CurrentUser:
    token = bearer_token(request)
    if not token:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in first: missing bearer token.")
    user = await user_from_token(request.app.state.verifier, token)
    # The metrics middleware reads the role from here.
    request.state.role = user.role
    request.state.user_id = user.id
    return user


def require_role(*roles: str):
    """Dependency factory: 403 unless the caller's role is one of `roles`."""

    async def dependency(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in roles:
            raise ApiError(403, "FORBIDDEN", "You do not have access to this endpoint.")
        return user

    return dependency


require_player = require_role(ROLE_PLAYER, ROLE_ADMIN)
require_admin = require_role(ROLE_ADMIN)
require_service = require_role(ROLE_SERVICE)
