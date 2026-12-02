"""AIPlayerRegistry: every AI player this service runs, grouped by room.

Each bot's player token comes from auth-service and has a random player id, so a restarted
pod could not recreate the same player. Bots are therefore written to MongoDB (ai.bots, one
write per bot) and reloaded on startup; a TTL index drops them when their token expires.
Without a database (tests) the registry is in memory only."""

import random
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING

from .personas import DEFAULT_PERSONA, PERSONAS, Persona


@dataclass
class Bot:
    player_id: str
    room_code: str
    nickname: str
    persona: str
    token: str
    expires_at: datetime

    @property
    def persona_obj(self) -> Persona:
        return PERSONAS.get(self.persona, PERSONAS[DEFAULT_PERSONA])


class AIPlayerRegistry:
    def __init__(self, db=None, rng: random.Random | None = None):
        self.db = db
        self.rng = rng or random.Random()
        self.rooms: dict[str, dict[str, Bot]] = {}

    async def ensure_indexes(self) -> None:
        if self.db is not None:
            await self.db.bots.create_index([("room_code", ASCENDING)])
            await self.db.bots.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)

    async def load(self) -> int:
        """Reload unexpired bots after a restart."""
        if self.db is None:
            return 0
        now = datetime.now(timezone.utc)
        count = 0
        async for doc in self.db.bots.find({"expires_at": {"$gt": now}}):
            doc.pop("_id", None)
            bot = Bot(**doc)
            self.rooms.setdefault(bot.room_code, {})[bot.player_id] = bot
            count += 1
        return count

    # ------------------------------------------------------------------ choosing

    def choose_persona(self, room_code: str, requested: str | None) -> Persona:
        """The requested persona if it exists, else one not yet used in the room (random)."""
        if requested and requested in PERSONAS:
            return PERSONAS[requested]
        used = {b.persona for b in self.bots_in(room_code)}
        free = [p for p in PERSONAS.values() if p.id not in used] or list(PERSONAS.values())
        return self.rng.choice(free)

    def choose_nickname(self, room_code: str, persona: Persona) -> str:
        """A nickname from the persona's pool that this room's bots are not using.
        room-service still makes it unique against the humans in the room."""
        taken = {b.nickname.lower() for b in self.bots_in(room_code)}
        free = [n for n in persona.nicknames if n.lower() not in taken]
        return self.rng.choice(free) if free else persona.nicknames[0]

    # ------------------------------------------------------------------ storage

    async def add(self, room_code: str, player_id: str, nickname: str, persona: str,
                  token: str, expires_in: int) -> Bot:
        bot = Bot(player_id=player_id, room_code=room_code.upper(), nickname=nickname, persona=persona,
                  token=token, expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in))
        self.rooms.setdefault(bot.room_code, {})[player_id] = bot
        if self.db is not None:
            await self.db.bots.replace_one({"_id": player_id}, {"_id": player_id, **asdict(bot)}, upsert=True)
        return bot

    def get(self, player_id: str) -> Bot | None:
        for bots in self.rooms.values():
            if player_id in bots:
                return bots[player_id]
        return None

    def bots_in(self, room_code: str) -> list[Bot]:
        return list(self.rooms.get((room_code or "").upper(), {}).values())

    async def remove(self, player_id: str) -> bool:
        bot = self.get(player_id)
        if bot is None:
            return False
        self.rooms[bot.room_code].pop(player_id, None)
        if not self.rooms[bot.room_code]:
            del self.rooms[bot.room_code]
        if self.db is not None:
            await self.db.bots.delete_one({"_id": player_id})
        return True

    async def remove_room(self, room_code: str) -> int:
        bots = self.rooms.pop((room_code or "").upper(), {})
        if bots and self.db is not None:
            await self.db.bots.delete_many({"room_code": room_code.upper()})
        return len(bots)

    def count(self) -> int:
        return sum(len(b) for b in self.rooms.values())
