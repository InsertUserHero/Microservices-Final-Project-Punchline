"""auth.users: registered accounts only. Guests and AI players are stateless tokens,
which keeps them off the free Atlas tier's operation budget."""

from datetime import datetime, timezone

from pymongo import ASCENDING, ReturnDocument

from .tokens import new_id


class UserRepository:
    def __init__(self, db):
        self.users = db["users"]

    async def ensure_indexes(self) -> None:
        await self.users.create_index([("username", ASCENDING)], unique=True)

    async def create(self, username: str, password_hash: str, role: str = "player") -> dict:
        doc = {
            "_id": new_id("u"),
            "username": username,
            "password_hash": password_hash,
            "role": role,
            "is_guest": False,
            "created_at": datetime.now(timezone.utc),
        }
        await self.users.insert_one(doc)  # DuplicateKeyError -> 409 via the shared handler
        return doc

    async def by_username(self, username: str) -> dict | None:
        return await self.users.find_one({"username": username})

    async def by_id(self, user_id: str) -> dict | None:
        return await self.users.find_one({"_id": user_id})

    async def page(self, page: int, size: int) -> tuple[list[dict], int]:
        total = await self.users.count_documents({})
        cursor = self.users.find({}, {"password_hash": 0}).sort("created_at", -1).skip((page - 1) * size).limit(size)
        return [doc async for doc in cursor], total

    async def set_role(self, user_id: str, role: str) -> dict | None:
        return await self.users.find_one_and_update(
            {"_id": user_id}, {"$set": {"role": role}},
            projection={"password_hash": 0}, return_document=ReturnDocument.AFTER,
        )

    async def upsert_admin(self, username: str, password_hash: str) -> dict:
        existing = await self.by_username(username)
        if existing:
            await self.users.update_one(
                {"_id": existing["_id"]}, {"$set": {"role": "admin", "password_hash": password_hash}}
            )
            return {**existing, "role": "admin"}
        return await self.create(username, password_hash, role="admin")
