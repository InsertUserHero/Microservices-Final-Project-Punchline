"""RoomCache: everything input-service needs to validate answers and votes, rebuilt
from Kafka (game.events, answers.submitted, votes.cast). input-service has no database."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from punchline_common.events import EventEnvelope

TOLERANCE_S = 0.25   # small allowance for clock skew; room-service's 1 s tally grace covers it


def to_ts(value: str | None) -> float:
    if not value:
        return 0.0
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


@dataclass
class Matchup:
    matchup_id: str
    player_a: str
    player_b: str
    answered: set[str] = field(default_factory=set)


@dataclass
class CachedRoom:
    code: str
    host_id: str = ""
    members: set[str] = field(default_factory=set)
    game_id: str | None = None
    answering_open: bool = False
    answer_deadline: float = 0.0
    matchups: dict[str, Matchup] = field(default_factory=dict)
    voting_matchup: str | None = None
    eligible: set[str] = field(default_factory=set)
    vote_deadline: float = 0.0
    voted: dict[str, set[str]] = field(default_factory=dict)
    ended_at: float | None = None


class RoomCache:
    def __init__(self):
        self.rooms: dict[str, CachedRoom] = {}
        self.matchup_room: dict[str, str] = {}

    def get(self, code: str) -> CachedRoom | None:
        return self.rooms.get(code.upper())

    def _room(self, event: EventEnvelope) -> CachedRoom:
        code = event.room_code or ""
        room = self.rooms.get(code)
        if room is None:
            room = self.rooms[code] = CachedRoom(code=code)
        return room

    def purge(self, max_age_s: float = 3600) -> None:
        cutoff = time.time() - max_age_s
        for code in [c for c, r in self.rooms.items() if r.ended_at and r.ended_at < cutoff]:
            for mid in self.rooms[code].matchups:
                self.matchup_room.pop(mid, None)
            del self.rooms[code]

    async def apply(self, event: EventEnvelope) -> None:
        p = event.payload
        room = self._room(event)
        t = event.event_type
        if t == "room.created":
            room.host_id = p["host_id"]
        elif t == "player.joined":
            room.members.add(p["id"])
        elif t == "player.left":
            room.members.discard(p["player_id"])
        elif t == "game.started":
            room.game_id = p["game_id"]
            room.matchups.clear()
            room.voted.clear()
            room.ended_at = None
        elif t == "prompts.assigned":
            room.matchups = {m["matchup_id"]: Matchup(m["matchup_id"], m["player_a"], m["player_b"])
                             for m in p["matchups"]}
            for mid in room.matchups:
                self.matchup_room[mid] = room.code
            room.answering_open = True
            room.answer_deadline = to_ts(p.get("answer_deadline"))
        elif t == "answering.closed":
            room.answering_open = False
        elif t == "voting.opened":
            room.voting_matchup = p["matchup_id"]
            room.eligible = set(p["eligible_voters"])
            room.vote_deadline = to_ts(p["vote_deadline"])
            room.voted.setdefault(p["matchup_id"], set())
        elif t == "voting.closed":
            if room.voting_matchup == p["matchup_id"]:
                room.voting_matchup = None
        elif t in ("game.over", "room.closed"):
            room.answering_open = False
            room.voting_matchup = None
            room.ended_at = time.time()
        elif t == "answer.submitted":
            m = room.matchups.get(p["matchup_id"])
            if m:
                m.answered.add(p["player_id"])
        elif t == "vote.cast":
            room.voted.setdefault(p["matchup_id"], set()).add(p["voter_id"])
