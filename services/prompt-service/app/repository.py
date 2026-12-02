"""prompt.prompts. Pack listings are computed with an aggregation, so there is no
separate packs collection to keep in sync."""

import re
from datetime import datetime, timezone

from pymongo import ASCENDING, TEXT, ReturnDocument, UpdateOne

from .schemas import PromptIn, PromptUpdate, prompt_id


class PromptRepository:
    def __init__(self, db):
        self.prompts = db["prompts"]

    async def ensure_indexes(self) -> None:
        await self.prompts.create_index([("pack", ASCENDING), ("active", ASCENDING), ("family_friendly", ASCENDING)])
        await self.prompts.create_index([("text", TEXT)])

    async def random(self, count: int, pack: str | None, family_friendly: bool | None, exclude: list[str]) -> list[dict]:
        match: dict = {"active": True}
        if pack:
            match["pack"] = pack
        if family_friendly:
            match["family_friendly"] = True
        if exclude:
            match["_id"] = {"$nin": exclude}
        pipeline = [{"$match": match}, {"$sample": {"size": count}}, {"$project": {"text": 1}}]
        return [doc async for doc in await self.prompts.aggregate(pipeline)]

    async def packs(self) -> list[dict]:
        pipeline = [
            {"$match": {"active": True}},
            {"$group": {"_id": "$pack", "prompt_count": {"$sum": 1},
                        "family_friendly_count": {"$sum": {"$cond": ["$family_friendly", 1, 0]}}}},
            {"$sort": {"_id": 1}},
        ]
        return [
            {"name": d["_id"], "prompt_count": d["prompt_count"], "family_friendly_count": d["family_friendly_count"]}
            async for d in await self.prompts.aggregate(pipeline)
        ]

    async def search(self, q: str | None, pack: str | None, active: bool | None, page: int, size: int):
        query: dict = {}
        if q:
            query["text"] = {"$regex": re.escape(q), "$options": "i"}
        if pack:
            query["pack"] = pack
        if active is not None:
            query["active"] = active
        total = await self.prompts.count_documents(query)
        cursor = self.prompts.find(query).sort("text", 1).skip((page - 1) * size).limit(size)
        return [d async for d in cursor], total

    async def get(self, pid: str) -> dict | None:
        return await self.prompts.find_one({"_id": pid})

    async def create(self, body: PromptIn, source: str = "admin") -> dict:
        doc = {
            "_id": prompt_id(body.text),
            **body.model_dump(),
            "active": True,
            "source": source,
            "times_used": 0,
            "sweeps": 0,
            "recent_matchups": [],
            "created_at": datetime.now(timezone.utc),
        }
        await self.prompts.insert_one(doc)  # duplicate text -> 409
        return doc

    async def update(self, pid: str, body: PromptUpdate) -> dict | None:
        changes = body.model_dump(exclude_none=True)
        if not changes:
            return await self.get(pid)
        return await self.prompts.find_one_and_update(
            {"_id": pid}, {"$set": changes}, return_document=ReturnDocument.AFTER
        )

    async def deactivate(self, pid: str) -> dict | None:
        return await self.prompts.find_one_and_update(
            {"_id": pid}, {"$set": {"active": False}}, return_document=ReturnDocument.AFTER
        )

    async def seed(self, prompts: list[PromptIn]) -> int:
        ops = [
            UpdateOne(
                {"_id": prompt_id(p.text)},
                {
                    "$set": {**p.model_dump(), "source": "seed", "active": True},
                    "$setOnInsert": {"times_used": 0, "sweeps": 0,
                                     "recent_matchups": [], "created_at": datetime.now(timezone.utc)},
                },
                upsert=True,
            )
            for p in prompts
        ]
        if not ops:
            return 0
        result = await self.prompts.bulk_write(ops, ordered=False)
        return result.upserted_count + result.modified_count

    async def record_result(self, pid: str, matchup_id: str, sweep: bool, margin: float | None) -> bool:
        """One idempotent write per matchup: skipped if this matchup was already counted."""
        update: dict = {
            "$inc": {"times_used": 1, "sweeps": 1 if sweep else 0},
            "$push": {"recent_matchups": {"$each": [matchup_id], "$slice": -50}},
        }
        if margin is not None:
            update["$min"] = {"closest_margin": margin}
        result = await self.prompts.update_one({"_id": pid, "recent_matchups": {"$ne": matchup_id}}, update)
        return result.modified_count == 1
