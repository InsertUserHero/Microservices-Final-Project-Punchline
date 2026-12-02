"""Generate the RS256 key pair auth-service signs tokens with.

Writes secrets/jwt_private.pem (git-ignored). Keep this file: the same key is
used locally and in the cluster, so service tokens minted with it stay valid
when you tear the cluster down and recreate it.

usage: python scripts/gen_keys.py [--force]
"""

import argparse
import pathlib
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = pathlib.Path(__file__).resolve().parent.parent
TARGET = ROOT / "secrets" / "jwt_private.pem"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="overwrite an existing key")
    args = parser.parse_args()

    if TARGET.exists() and not args.force:
        print(f"{TARGET} already exists; use --force to replace it (this invalidates every token).")
        return 0

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_bytes(pem)
    print(f"Wrote {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
