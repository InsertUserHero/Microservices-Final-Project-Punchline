"""Signing keys, the JWKS document and token issuing."""

import base64
import hashlib
import pathlib
import secrets
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from punchline_common.auth import ROLE_PLAYER, ROLE_SERVICE

from .config import Settings


def load_private_key(settings: Settings) -> RSAPrivateKey:
    if settings.jwt_private_key:
        pem = settings.jwt_private_key.replace("\\n", "\n").encode()
    elif settings.jwt_private_key_file:
        pem = pathlib.Path(settings.jwt_private_key_file).read_bytes()
    else:
        raise RuntimeError(
            "No signing key: set JWT_PRIVATE_KEY or JWT_PRIVATE_KEY_FILE "
            "(run `python scripts/gen_keys.py` to create secrets/jwt_private.pem)."
        )
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, RSAPrivateKey):
        raise RuntimeError("JWT key must be an RSA private key")
    return key


def key_id(private_key: RSAPrivateKey) -> str:
    der = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.urlsafe_b64encode(hashlib.sha256(der).digest()[:9]).decode().rstrip("=")


def jwks_document(private_key: RSAPrivateKey) -> dict[str, Any]:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk.update({"kid": key_id(private_key), "use": "sig", "alg": "RS256"})
    return {"keys": [jwk]}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


class TokenIssuer:
    def __init__(self, private_key: RSAPrivateKey, settings: Settings):
        self.private_key = private_key
        self.kid = key_id(private_key)
        self.settings = settings

    def _sign(self, *, sub: str, role: str, nickname: str, ttl: int, typ: str = "access", **extra) -> str:
        now = int(time.time())
        claims = {
            "iss": self.settings.jwt_issuer,
            "sub": sub,
            "iat": now,
            "exp": now + ttl,
            "role": role,
            "nickname": nickname,
            "typ": typ,
            **extra,
        }
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": self.kid})

    def user_tokens(self, user: dict) -> dict[str, Any]:
        s = self.settings
        common = {"sub": user["_id"], "role": user["role"], "nickname": user["username"]}
        return {
            "access_token": self._sign(**common, ttl=s.access_ttl_seconds),
            "refresh_token": self._sign(**common, ttl=s.refresh_ttl_seconds, typ="refresh"),
            "token_type": "bearer",
            "expires_in": s.access_ttl_seconds,
        }

    def access_for_user(self, user: dict) -> dict[str, Any]:
        token = self._sign(sub=user["_id"], role=user["role"], nickname=user["username"],
                           ttl=self.settings.access_ttl_seconds)
        return {"access_token": token, "token_type": "bearer", "expires_in": self.settings.access_ttl_seconds}

    def guest(self, nickname: str) -> dict[str, Any]:
        sub = new_id("g")
        token = self._sign(sub=sub, role=ROLE_PLAYER, nickname=nickname,
                           ttl=self.settings.guest_ttl_seconds, is_guest=True)
        return {"access_token": token, "token_type": "bearer",
                "expires_in": self.settings.guest_ttl_seconds, "user_id": sub}

    def ai_player(self, nickname: str, persona: str) -> dict[str, Any]:
        sub = new_id("ai")
        token = self._sign(sub=sub, role=ROLE_PLAYER, nickname=nickname,
                           ttl=self.settings.ai_ttl_seconds, is_ai=True, persona=persona)
        return {"access_token": token, "token_type": "bearer",
                "expires_in": self.settings.ai_ttl_seconds, "user_id": sub}

    def service(self, service_name: str) -> str:
        return self._sign(sub=service_name, role=ROLE_SERVICE, nickname=service_name,
                          ttl=self.settings.service_ttl_seconds)
