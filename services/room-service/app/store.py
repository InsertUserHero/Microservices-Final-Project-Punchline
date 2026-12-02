"""Room state: active rooms live in memory (room-service is their only writer) and
are written through to MongoDB on every change. Timers are persisted so a
restarted pod resumes every game where it stopped.

With db=None everything stays in memory (unit tests)."""

import secrets
from datetime import datetime, timezone

from pymongo import ASCENDING, ReturnDocument

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # no I or O


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class RoomStore:
    def __init__(self, db=None):
        self.db = db
        self.rooms: dict[str, dict] = {}
        self._timers_mem: dict[str, dict] = {}
        self.games_mem: list[dict] = []

    async def ensure_indexes(self) -> None:
        if self.db is None:
            return
        await self.db.rooms.create_index(
            [("room_code", ASCENDING)], unique=True, partialFilterExpression={"active": True}
        )
        await self.db.rooms.create_index([("phase", ASCENDING)])
        await self.db.games.create_index([("game_id", ASCENDING)], unique=True)
        await self.db.games.create_index([("ended_at", ASCENDING)])
        await self.db.games.create_index([("players.id", ASCENDING), ("ended_at", ASCENDING)])
        await self.db.timers.create_index([("fired_at", ASCENDING), ("due_at", ASCENDING)])

    async def load_active(self) -> int:
        if self.db is None:
            return 0
        async for doc in self.db.rooms.find({"active": True}):
            self.rooms[doc["room_code"]] = doc
        return len(self.rooms)

    def new_code(self) -> str:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(4))
            if code not in self.rooms:
                return code

    def get(self, code: str) -> dict | None:
        return self.rooms.get(code.upper())

    async def save(self, room: dict) -> None:
        room["updated_at"] = iso(now())
        if room.get("active"):
            self.rooms[room["room_code"]] = room   # closed rooms never come back into memory
        if self.db is not None:
            await self.db.rooms.replace_one({"_id": room["_id"]}, room, upsert=True)

    async def close(self, room: dict) -> None:
        room["active"] = False
        await self.save(room)
        self.rooms.pop(room["room_code"], None)

    async def save_game(self, summary: dict) -> None:
        if self.db is None:
            self.games_mem.append(summary)
            return
        await self.db.games.replace_one({"game_id": summary["game_id"]}, summary, upsert=True)

    async def recent_games(self, page: int, size: int) -> tuple[list[dict], int]:
        if self.db is None:
            games = sorted(self.games_mem, key=lambda g: g["ended_at"], reverse=True)
            return games[(page - 1) * size: page * size], len(games)
        total = await self.db.games.count_documents({})
        cursor = self.db.games.find({}, {"_id": 0, "matchups": 0}).sort("ended_at", -1).skip((page - 1) * size).limit(size)
        return [g async for g in cursor], total

    async def games_for_player(self, player_id: str, limit: int) -> list[dict]:
        """Finished games a player played in, newest first, without the matchup details."""
        if self.db is None:
            games = [g for g in self.games_mem if any(p["id"] == player_id for p in g["players"])]
            games.sort(key=lambda g: g["ended_at"], reverse=True)
            return [{k: v for k, v in g.items() if k != "matchups"} for g in games[:limit]]
        cursor = self.db.games.find({"players.id": player_id}, {"_id": 0, "matchups": 0}).sort("ended_at", -1).limit(limit)
        return [g async for g in cursor]

    async def get_game(self, game_id: str) -> dict | None:
        if self.db is None:
            return next((g for g in self.games_mem if g["game_id"] == game_id), None)
        return await self.db.games.find_one({"game_id": game_id}, {"_id": 0})

    # ---- timers ----
    async def add_timer(self, room_code: str, kind: str, due_at: datetime, ref: str | None) -> dict:
        timer = {"_id": "t_" + secrets.token_hex(6), "room_code": room_code, "kind": kind,
                 "ref": ref, "due_at": iso(due_at), "fired_at": None}
        if self.db is None:
            self._timers_mem[timer["_id"]] = timer
        else:
            await self.db.timers.insert_one(timer)
        return timer

    async def claim_timer(self, timer_id: str) -> bool:
        """Atomically mark a timer fired. False if it already fired or was cancelled."""
        if self.db is None:
            timer = self._timers_mem.get(timer_id)
            if not timer or timer["fired_at"]:
                return False
            timer["fired_at"] = iso(now())
            return True
        doc = await self.db.timers.find_one_and_update(
            {"_id": timer_id, "fired_at": None}, {"$set": {"fired_at": iso(now())}},
            return_document=ReturnDocument.AFTER,
        )
        return doc is not None

    async def pending_timers(self) -> list[dict]:
        if self.db is None:
            return [t for t in self._timers_mem.values() if not t["fired_at"]]
        return [t async for t in self.db.timers.find({"fired_at": None})]
