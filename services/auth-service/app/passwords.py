"""bcrypt hashing, run in a worker thread so it never blocks the event loop."""

import bcrypt
from starlette.concurrency import run_in_threadpool


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


async def hash_password(password: str) -> str:
    return await run_in_threadpool(_hash, password)


async def verify_password(password: str, hashed: str) -> bool:
    return await run_in_threadpool(_verify, password, hashed)


# A real hash, so logins for unknown usernames take as long as for known ones.
DUMMY_HASH = _hash("not-a-real-password")
