"""Admin commands.

  python -m app.cli create-admin <username> <password>
  python -m app.cli mint-service-token <service-name>
"""

import argparse
import asyncio
import sys

from punchline_common.mongo import close_client, get_database

from .config import Settings
from .passwords import hash_password
from .repository import UserRepository
from .tokens import TokenIssuer, load_private_key


async def create_admin(settings: Settings, username: str, password: str) -> None:
    if len(password) < 8:
        sys.exit("password must be at least 8 characters")
    repo = UserRepository(get_database(settings))
    await repo.ensure_indexes()
    user = await repo.upsert_admin(username.lower(), await hash_password(password))
    await close_client()
    print(f"admin ready: {user['username']} ({user['_id']})")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="create or promote an admin account")
    admin.add_argument("username")
    admin.add_argument("password")
    mint = sub.add_parser("mint-service-token", help="print a 30-day service token")
    mint.add_argument("service")
    args = parser.parse_args()

    settings = Settings()
    if args.command == "create-admin":
        asyncio.run(create_admin(settings, args.username, args.password))
    else:
        print(TokenIssuer(load_private_key(settings), settings).service(args.service))


if __name__ == "__main__":
    main()
