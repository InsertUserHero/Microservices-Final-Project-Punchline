"""Event envelope and topic names shared by every producer and consumer."""

import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class Topics:
    GAME_EVENTS = "game.events"
    ANSWERS_SUBMITTED = "answers.submitted"
    VOTES_CAST = "votes.cast"
    MATCHUP_RESULTS = "matchup.results"
    SCORES_UPDATED = "scores.updated"
    METRICS_REQUESTS = "metrics.requests"
    DLQ = "dlq"

    ALL = (GAME_EVENTS, ANSWERS_SUBMITTED, VOTES_CAST, MATCHUP_RESULTS, SCORES_UPDATED, METRICS_REQUESTS, DLQ)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class EventEnvelope(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    event_type: str
    schema_version: int = 1
    room_code: str | None = None
    game_id: str | None = None
    room_seq: int | None = None
    occurred_at: datetime = Field(default_factory=_now)
    producer: str = "unknown"
    trace_id: str = Field(default_factory=lambda: secrets.token_hex(8))
    payload: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def new(
        cls,
        event_type: str,
        payload: dict[str, Any] | BaseModel,
        *,
        producer: str,
        room_code: str | None = None,
        game_id: str | None = None,
        room_seq: int | None = None,
        trace_id: str | None = None,
    ) -> "EventEnvelope":
        if isinstance(payload, BaseModel):
            payload = payload.model_dump(mode="json")
        kwargs: dict[str, Any] = {}
        if trace_id:
            kwargs["trace_id"] = trace_id
        return cls(
            event_type=event_type,
            payload=payload,
            producer=producer,
            room_code=room_code,
            game_id=game_id,
            room_seq=room_seq,
            **kwargs,
        )

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# ---- Typed payloads (validate with Model.model_validate(envelope.payload)) ----

class RequestCompleted(BaseModel):
    service: str
    pod: str
    kind: Literal["http", "ws"] = "http"
    method: str
    route: str
    status: int
    latency_ms: float
    role: str = "anonymous"


class VoteCast(BaseModel):
    matchup_id: str
    voter_id: str
    answer_slot: Literal["A", "B"]


class TallyRequested(BaseModel):
    matchup_id: str
    game_id: str
    round: int
    multiplier: int
    prompt_id: str
    authors: dict[Literal["A", "B"], str | None]
    nicknames: dict[Literal["A", "B"], str | None] = Field(default_factory=dict)
    status: Literal["scored", "forfeit", "void"]
    # For a forfeit: the slot whose author did answer (it wins the whole pool).
    answered_slot: Literal["A", "B"] | None = None


class MatchupResult(BaseModel):
    matchup_id: str
    game_id: str = ""
    prompt_id: str
    round: int
    status: Literal["scored", "forfeit", "void"]
    votes: dict[Literal["A", "B"], int]
    authors: dict[Literal["A", "B"], str | None]
    points: dict[Literal["A", "B"], int]
    sweep: bool = False
    winner_id: str | None = None
