"""Vote buffering, tallying and safe offset commits.

Votes for a room and room-service's tally.requested marker share a partition of
votes.cast (same key), so when the marker arrives every vote for that matchup is
already in this pod's buffer. No vote is ever written to MongoDB.

Offsets are committed only up to the first vote of the oldest still-open matchup in
each partition, so a restarted or rebalanced pod re-reads any votes it lost."""

import math
import time
from collections import deque
from dataclasses import dataclass, field

from punchline_common.events import EventEnvelope, MatchupResult, TallyRequested, Topics

OPEN_MATCHUP_TTL_S = 600


def round10(x: float) -> int:
    return int(math.floor(x / 10 + 0.5)) * 10


def calculate(marker: TallyRequested, votes: dict[str, str]) -> MatchupResult:
    """Points per the game rules: vote share of the pool, sweep bonus, forfeit, void."""
    pool = 1000 * marker.multiplier
    counts = {"A": 0, "B": 0}
    points = {"A": 0, "B": 0}
    sweep = False
    if marker.status == "forfeit" and marker.answered_slot:
        points[marker.answered_slot] = pool
    elif marker.status == "scored":
        for slot in votes.values():
            counts[slot] += 1
        total = counts["A"] + counts["B"]
        if total:
            points = {s: round10(pool * counts[s] / total) for s in ("A", "B")}
            if total >= 2 and (counts["A"] == 0 or counts["B"] == 0):
                sweep = True
                winner = "A" if counts["A"] else "B"
                points[winner] += 250 * marker.multiplier
    winner_id = None
    if points["A"] != points["B"]:
        winner_id = marker.authors["A"] if points["A"] > points["B"] else marker.authors["B"]
    return MatchupResult(
        matchup_id=marker.matchup_id, game_id=marker.game_id, prompt_id=marker.prompt_id,
        round=marker.round, status=marker.status, votes=counts, authors=marker.authors,
        points=points, sweep=sweep, winner_id=winner_id,
    )


@dataclass
class OpenMatchup:
    tp: tuple[str, int]
    first_offset: int
    votes: dict[str, str] = field(default_factory=dict)
    opened_at: float = field(default_factory=time.time)


class Tallier:
    def __init__(self, repo, producer, service_name: str = "scoring-service"):
        self.repo = repo
        self.producer = producer
        self.service_name = service_name
        self.consumer = None                 # set after the consumer is built
        self.open: dict[str, OpenMatchup] = {}
        self.last_seen: dict[tuple[str, int], int] = {}
        self.processed: set[str] = set()
        self._processed_order: deque[str] = deque()
        self.totals: dict[str, dict[str, int]] = {}   # game_id -> player_id -> points

    def _position(self) -> tuple[tuple[str, int], int]:
        if self.consumer is not None and self.consumer.current:
            topic, partition, offset = self.consumer.current
            return (topic, partition), offset
        return (Topics.VOTES_CAST, 0), 0

    def _mark_processed(self, matchup_id: str) -> None:
        self.processed.add(matchup_id)
        self._processed_order.append(matchup_id)
        while len(self._processed_order) > 20000:
            self.processed.discard(self._processed_order.popleft())

    def commit_offsets(self) -> dict[tuple[str, int], int]:
        cutoff = time.time() - OPEN_MATCHUP_TTL_S
        for mid in [m for m, o in self.open.items() if o.opened_at < cutoff]:
            del self.open[mid]               # the marker never came (room deleted)
        result = {}
        for tp, last in self.last_seen.items():
            starts = [o.first_offset for o in self.open.values() if o.tp == tp]
            result[tp] = min(starts) if starts else last + 1
        return result

    async def on_vote(self, event: EventEnvelope) -> None:
        tp, offset = self._position()
        self.last_seen[tp] = offset
        p = event.payload
        mid = p["matchup_id"]
        if mid in self.processed:
            return                           # arrived after the tally: too late
        entry = self.open.get(mid)
        if entry is None:
            entry = self.open[mid] = OpenMatchup(tp=tp, first_offset=offset)
        entry.votes.setdefault(p["voter_id"], p["answer_slot"])   # first vote counts

    async def _ensure_game(self, game_id: str) -> None:
        if game_id in self.totals:
            return
        totals: dict[str, int] = {}
        for doc in await self.repo.for_game(game_id):     # after a restart: rebuild from MongoDB
            self._mark_processed(doc["matchup_id"])
            for slot in ("A", "B"):
                author = doc["authors"].get(slot)
                if author:
                    totals[author] = totals.get(author, 0) + doc["points"].get(slot, 0)
        self.totals[game_id] = totals

    async def on_tally(self, event: EventEnvelope) -> None:
        tp, offset = self._position()
        self.last_seen[tp] = offset
        marker = TallyRequested.model_validate(event.payload)
        await self._ensure_game(marker.game_id)
        if marker.matchup_id in self.processed:
            return
        entry = self.open.pop(marker.matchup_id, None)
        result = calculate(marker, entry.votes if entry else {})
        await self.repo.save({**result.model_dump(), "room_code": event.room_code,
                              "nicknames": marker.nicknames})
        self._mark_processed(marker.matchup_id)

        totals = self.totals[marker.game_id]
        for slot in ("A", "B"):
            author = marker.authors.get(slot)
            if author:
                totals[author] = totals.get(author, 0) + result.points[slot]

        trace = event.trace_id
        await self.producer.send(Topics.MATCHUP_RESULTS, EventEnvelope.new(
            "matchup.result", result, producer=self.service_name, room_code=event.room_code,
            game_id=marker.game_id, trace_id=trace))
        for slot in ("A", "B"):
            author = marker.authors.get(slot)
            if author:
                await self.producer.send(Topics.SCORES_UPDATED, EventEnvelope.new("score.updated", {
                    "game_id": marker.game_id, "player_id": author,
                    "nickname": marker.nicknames.get(slot) or author,
                    "delta": result.points[slot], "total": totals[author],
                }, producer=self.service_name, room_code=event.room_code, game_id=marker.game_id, trace_id=trace))
