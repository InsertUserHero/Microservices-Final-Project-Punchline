"""Answers and votes: validate against the in-memory cache, then publish to Kafka.
No database read or write happens on this path."""

import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from punchline_common.auth import CurrentUser, require_player
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, Topics

from .cache import TOLERANCE_S, CachedRoom

router = APIRouter(prefix="/api/input", tags=["input"])


class AnswerIn(BaseModel):
    room_code: str = Field(min_length=4, max_length=4)
    matchup_id: str
    text: str = Field(min_length=1, max_length=80)

    @field_validator("text")
    @classmethod
    def clean(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("answer cannot be blank")
        return v


class VoteIn(BaseModel):
    room_code: str = Field(min_length=4, max_length=4)
    matchup_id: str
    answer_slot: Literal["A", "B"]


def cached_room(request: Request, code: str) -> CachedRoom:
    room = request.app.state.cache.get(code)
    if room is None or not room.game_id:
        raise ApiError(404, "ROOM_NOT_FOUND", "No game is running in that room.")
    return room


def accepted() -> JSONResponse:
    return JSONResponse({"status": "accepted"}, status_code=202)


@router.post("/answers", status_code=202)
async def submit_answer(body: AnswerIn, request: Request, user: CurrentUser = Depends(require_player)):
    """202 accepted; 403 not your matchup; 409 already answered; 410 past the deadline."""
    room = cached_room(request, body.room_code)
    m = room.matchups.get(body.matchup_id)
    if m is None or user.id not in (m.player_a, m.player_b):
        raise ApiError(403, "NOT_YOUR_MATCHUP", "That prompt is not yours.")
    if not room.answering_open or time.time() > room.answer_deadline + TOLERANCE_S:
        raise ApiError(410, "ANSWERING_CLOSED", "Time is up for answers.")
    if user.id in m.answered:
        raise ApiError(409, "ALREADY_ANSWERED", "You already answered that prompt.")
    m.answered.add(user.id)   # blocks a double submit to this pod right away
    event = EventEnvelope.new("answer.submitted", {
        "matchup_id": m.matchup_id, "player_id": user.id, "text": body.text,
        "submitted_at": time.time(),
    }, producer="input-service", room_code=room.code, game_id=room.game_id)
    try:
        await request.app.state.producer.send(Topics.ANSWERS_SUBMITTED, event, key=room.code)
    except Exception:
        m.answered.discard(user.id)   # let the player retry
        raise
    return accepted()


@router.post("/votes", status_code=202)
async def cast_vote(body: VoteIn, request: Request, user: CurrentUser = Depends(require_player)):
    """202 accepted; 403 author or not in the room; 409 already voted; 410 voting closed."""
    room = cached_room(request, body.room_code)
    if room.voting_matchup != body.matchup_id or time.time() > room.vote_deadline + TOLERANCE_S:
        raise ApiError(410, "VOTING_CLOSED", "Voting on that matchup is closed.")
    if user.id not in room.eligible:
        m = room.matchups.get(body.matchup_id)
        if m and user.id in (m.player_a, m.player_b):
            raise ApiError(403, "OWN_MATCHUP", "You cannot vote on your own matchup.")
        raise ApiError(403, "NOT_IN_ROOM", "Join the room to vote.")
    voters = room.voted.setdefault(body.matchup_id, set())
    if user.id in voters:
        raise ApiError(409, "ALREADY_VOTED", "You already voted.")
    voters.add(user.id)
    event = EventEnvelope.new("vote.cast", {
        "matchup_id": body.matchup_id, "voter_id": user.id, "answer_slot": body.answer_slot,
    }, producer="input-service", room_code=room.code, game_id=room.game_id)
    try:
        await request.app.state.producer.send(Topics.VOTES_CAST, event, key=room.code)
    except Exception:
        voters.discard(user.id)
        raise
    return accepted()


@router.get("/answers/{room_code}/status")
async def answer_status(room_code: str, request: Request, user: CurrentUser = Depends(require_player)):
    """Host only: who has answered how many of their prompts (no text)."""
    room = cached_room(request, room_code)
    if user.id != room.host_id:
        raise ApiError(403, "NOT_HOST", "Only the host can see this.")
    status: dict[str, dict] = {}
    for m in room.matchups.values():
        for pid in (m.player_a, m.player_b):
            row = status.setdefault(pid, {"player_id": pid, "answered": 0, "total": 0})
            row["total"] += 1
            row["answered"] += pid in m.answered
    return {"players": list(status.values())}


@router.get("/votes/{matchup_id}/count")
async def vote_count(matchup_id: str, request: Request, user: CurrentUser = Depends(require_player)):
    """Host only: votes received so far (count only)."""
    code = request.app.state.cache.matchup_room.get(matchup_id)
    room = cached_room(request, code or "")
    if user.id != room.host_id:
        raise ApiError(403, "NOT_HOST", "Only the host can see this.")
    eligible = len(room.eligible) if room.voting_matchup == matchup_id else None
    return {"matchup_id": matchup_id, "votes": len(room.voted.get(matchup_id, ())), "eligible": eligible}
