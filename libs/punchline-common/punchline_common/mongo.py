"""One async MongoDB client per process (PyMongo's native async API)."""

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from .config import BaseServiceSettings

_client: AsyncMongoClient | None = None


def get_client(settings: BaseServiceSettings) -> AsyncMongoClient:
    global _client
    if _client is None:
        _client = AsyncMongoClient(
            settings.mongodb_uri,
            maxPoolSize=settings.mongodb_max_pool_size,
            serverSelectionTimeoutMS=5000,
            appname=settings.service_name,
            tz_aware=True,
        )
    return _client


def get_database(settings: BaseServiceSettings) -> AsyncDatabase:
    if not settings.mongodb_db:
        raise RuntimeError("MONGODB_DB is not set")
    return get_client(settings)[settings.mongodb_db]


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
