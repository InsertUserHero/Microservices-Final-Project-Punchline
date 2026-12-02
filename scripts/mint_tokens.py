"""Mint the three service tokens from secrets/jwt_private.pem and write them into a
KEY=value file (default .env; use --file secrets/cloud.env for the cloud).

usage: python scripts/mint_tokens.py [--file .env] [--days 30]
Needs pyjwt[crypto] (pip install "pyjwt[crypto]").
"""

import argparse
import base64
import hashlib
import pathlib
import time

import jwt
from cryptography.hazmat.primitives import serialization

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOKENS = {
    "SERVICE_TOKEN_ROOM": "room-service",
    "SERVICE_TOKEN_REALTIME": "realtime-service",
    "SERVICE_TOKEN_AI_PLAYER": "ai-player-service",
}


def key_id(private_key) -> str:   # must match auth-service's app/tokens.py
    der = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.urlsafe_b64encode(hashlib.sha256(der).digest()[:9]).decode().rstrip("=")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=".env")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--issuer", default="punchline-auth")
    args = parser.parse_args()

    key = serialization.load_pem_private_key((ROOT / "secrets" / "jwt_private.pem").read_bytes(), password=None)
    now = int(time.time())
    values = {}
    for var, service in TOKENS.items():
        claims = {"iss": args.issuer, "sub": service, "iat": now, "exp": now + args.days * 86400,
                  "role": "service", "nickname": service, "typ": "access"}
        values[var] = jwt.encode(claims, key, algorithm="RS256", headers={"kid": key_id(key)})

    target = ROOT / args.file
    lines = target.read_text().splitlines() if target.exists() else []
    seen = set()
    for i, line in enumerate(lines):
        name = line.split("=", 1)[0].strip()
        if name in values:
            lines[i] = f"{name}={values[name]}"
            seen.add(name)
    lines += [f"{k}={v}" for k, v in values.items() if k not in seen]
    target.write_text("\n".join(lines) + "\n")
    print(f"Wrote {len(values)} service tokens ({args.days} days) to {target}")


if __name__ == "__main__":
    main()
