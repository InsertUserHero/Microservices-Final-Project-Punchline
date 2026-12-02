"""Helpers for service tests: an in-process RSA key and token factory."""

import time
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from .auth import StaticKeyVerifier

ISSUER = "punchline-auth"


class TestKeys:
    __test__ = False  # not a pytest test class

    def __init__(self, issuer: str = ISSUER):
        self.issuer = issuer
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = self.private_key.public_key()

    def verifier(self) -> StaticKeyVerifier:
        return StaticKeyVerifier(self.public_key, self.issuer)

    def token(self, role: str = "player", sub: str | None = None, nickname: str = "tester",
              ttl: int = 600, typ: str = "access", **extra) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": sub or f"u_{uuid.uuid4().hex[:8]}",
            "iat": now,
            "exp": now + ttl,
            "role": role,
            "nickname": nickname,
            "typ": typ,
            **extra,
        }
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": "test"})

    def headers(self, role: str = "player", **kwargs) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(role, **kwargs)}"}
