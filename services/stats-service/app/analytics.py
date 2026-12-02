"""Game analytics, live counters, service health probes and Kafka lag."""

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import httpx
from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.admin import AIOKafkaAdminClient

from punchline_common.events import EventEnvelope, Topics

log = logging.getLogger(__name__)

CONSUMER_GROUPS = ["room-svc", "scoring-svc", "leaderboard-svc", "stats-svc", "prompt-svc", "ai-player-svc"]


class GameAnalytics:
    def __init__(self, db=None):
        self.db = db
        self.active_rooms: dict[str, float] = {}
        self.event_times: deque[float] = deque()
        self.recent_games: deque[dict] = deque(maxlen=50)
        self.mem_daily: dict[str, dict] = {}

    async def on_event(self, event: EventEnvelope) -> None:
        now = time.time()
        self.event_times.append(now)
        while self.event_times and self.event_times[0] < now - 60:
            self.event_times.popleft()
        code = event.room_code or ""
        if event.event_type == "room.closed":
            self.active_rooms.pop(code, None)
        else:
            self.active_rooms[code] = now
        if event.event_type == "game.over":
            await self._record_game(event.payload)

    async def _record_game(self, game: dict) -> None:
        players = game.get("players", [])
        ai = sum(1 for p in players if p.get("is_ai"))
        day = (game.get("ended_at") or datetime.now(timezone.utc).isoformat())[:10]
        inc = {"games": 1, "players": len(players), "ai_players": ai,
               "audience": game.get("audience", 0), "total_length_s": game.get("length_s", 0)}
        self.recent_games.appendleft({k: game.get(k) for k in ("game_id", "room_code", "ended_at", "length_s", "audience")}
                                     | {"players": len(players), "ai_players": ai})
        if self.db is None:
            row = self.mem_daily.setdefault(day, {"day": day})
            for k, v in inc.items():
                row[k] = row.get(k, 0) + v
            return
        await self.db.game_daily.update_one({"_id": day}, {"$inc": inc, "$setOnInsert": {"day": day}}, upsert=True)

    def active(self, within_s: int = 1800) -> int:
        cutoff = time.time() - within_s
        return sum(1 for ts in self.active_rooms.values() if ts >= cutoff)

    def events_per_s(self) -> float:
        return round(len(self.event_times) / 60, 2)

    async def daily(self, days: int) -> list[dict]:
        since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).date().isoformat()
        if self.db is None:
            rows = [r for d, r in self.mem_daily.items() if d >= since]
        else:
            rows = [r async for r in self.db.game_daily.find({"day": {"$gte": since}}, {"_id": 0})]
        rows.sort(key=lambda r: r["day"])
        return rows


class HealthProber:
    """Polls each service's /health, so the dashboard can show up/down."""

    def __init__(self, urls: dict[str, str]):
        self.urls = urls
        self.status: dict[str, dict] = {}

    async def probe_once(self) -> None:
        async with httpx.AsyncClient(timeout=2.0) as client:
            async def one(name, url):
                started = time.perf_counter()
                try:
                    r = await client.get(url.rstrip("/") + "/health")
                    ok = r.status_code == 200
                except httpx.HTTPError:
                    ok = False
                self.status[name] = {"up": ok, "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                                     "checked_at": datetime.now(timezone.utc).isoformat()}
            await asyncio.gather(*(one(n, u) for n, u in self.urls.items()))

    async def run(self, every_s: float = 15) -> None:
        while True:
            try:
                await self.probe_once()
            except Exception:
                log.exception("health probe failed")
            await asyncio.sleep(every_s)


class KafkaLagReader:
    """Every 30 s: end offsets per topic (messages per minute) and lag per consumer group."""

    def __init__(self, bootstrap: str):
        self.bootstrap = bootstrap
        self.history: deque[dict] = deque(maxlen=120)
        self.latest: dict = {}
        self._prev: tuple[float, dict[str, int]] | None = None

    async def sample(self, consumer: AIOKafkaConsumer, admin: AIOKafkaAdminClient) -> None:
        await consumer.topics()   # refresh metadata
        tps = [TopicPartition(t, p) for t in Topics.ALL for p in (consumer.partitions_for_topic(t) or ())]
        ends = await consumer.end_offsets(tps)
        totals: dict[str, int] = {}
        for tp, end in ends.items():
            totals[tp.topic] = totals.get(tp.topic, 0) + end
        now = time.time()
        per_minute = {}
        if self._prev:
            elapsed = max(now - self._prev[0], 1)
            per_minute = {t: round((totals[t] - self._prev[1].get(t, 0)) * 60 / elapsed, 1) for t in totals}
        self._prev = (now, totals)
        lag = {}
        for group in CONSUMER_GROUPS:
            try:
                offsets = await admin.list_consumer_group_offsets(group)
            except Exception:
                continue
            if not offsets:
                continue
            lag[group] = sum(max(ends.get(tp, 0) - om.offset, 0) for tp, om in offsets.items() if om.offset >= 0)
        self.latest = {"sampled_at": datetime.now(timezone.utc).isoformat(), "messages_total": totals,
                       "messages_per_minute": per_minute, "lag_by_group": lag}
        self.history.append(self.latest)

    async def run(self, every_s: float = 30) -> None:
        consumer = AIOKafkaConsumer(bootstrap_servers=self.bootstrap, group_id=None)
        admin = AIOKafkaAdminClient(bootstrap_servers=self.bootstrap)
        await consumer.start()
        await admin.start()
        try:
            while True:
                try:
                    await self.sample(consumer, admin)
                except Exception:
                    log.warning("kafka lag sample failed", exc_info=True)
                await asyncio.sleep(every_s)
        finally:
            await consumer.stop()
            await admin.close()
