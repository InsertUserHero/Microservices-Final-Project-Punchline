from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, Request
from pymongo import ASCENDING

from punchline_common.app import build_service_app
from punchline_common.auth import CurrentUser, require_player
from punchline_common.config import BaseServiceSettings
from punchline_common.errors import ApiError
from punchline_common.events import Topics
from punchline_common.kafka import EventConsumer

from .scoring import Tallier


class Settings(BaseServiceSettings):
    service_name: str = "scoring-service"
    mongodb_db: str = "scoring"


class MatchupRepository:
    """scoring.matchups: one document per matchup, written once (upsert)."""

    def __init__(self, db=None):
        self.db = db
        self.mem: dict[str, dict] = {}

    async def ensure_indexes(self) -> None:
        if self.db is not None:
            await self.db.matchups.create_index([("game_id", ASCENDING)])

    async def save(self, doc: dict) -> None:
        doc = {**doc, "_id": doc["matchup_id"], "created_at": datetime.now(timezone.utc).isoformat()}
        if self.db is None:
            self.mem[doc["_id"]] = doc
        else:
            await self.db.matchups.replace_one({"_id": doc["_id"]}, doc, upsert=True)

    async def get(self, matchup_id: str) -> dict | None:
        if self.db is None:
            return self.mem.get(matchup_id)
        return await self.db.matchups.find_one({"_id": matchup_id})

    async def for_game(self, game_id: str) -> list[dict]:
        if self.db is None:
            return [d for d in self.mem.values() if d["game_id"] == game_id]
        return [d async for d in self.db.matchups.find({"game_id": game_id}).sort("_id", 1)]


router = APIRouter(prefix="/api/scoring", tags=["scoring"])


def public(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k not in ("_id",)}


@router.get("/matchups/{matchup_id}")
async def get_matchup(matchup_id: str, request: Request, _: CurrentUser = Depends(require_player)):
    doc = await request.app.state.repo.get(matchup_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "No result for that matchup yet.")
    return public(doc)


@router.get("/games/{game_id}/matchups")
async def game_matchups(game_id: str, request: Request, _: CurrentUser = Depends(require_player)):
    return {"game_id": game_id, "matchups": [public(d) for d in await request.app.state.repo.for_game(game_id)]}


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    tallier: Tallier = app.state.tallier
    consumer = EventConsumer(
        name="scoring", bootstrap=s.kafka_bootstrap, topics=[Topics.VOTES_CAST],
        group_id="scoring-svc", producer=app.state.producer, start_from="latest", enabled=s.kafka_enabled,
    )
    consumer.on("vote.cast", tallier.on_vote)
    consumer.on("tally.requested", tallier.on_tally)
    consumer.commit_offsets = tallier.commit_offsets
    tallier.consumer = consumer
    return [consumer]


def create_app(settings: Settings | None = None, verifier=None, use_mongo: bool = True) -> FastAPI:
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        app.state.repo = MatchupRepository(app.state.db)
        await app.state.repo.ensure_indexes()
        app.state.tallier = Tallier(app.state.repo, app.state.producer, settings.service_name)

    return build_service_app(
        settings, title="Punchline scoring-service", api_prefix="/api/scoring", routers=[router],
        verifier=verifier, use_mongo=use_mongo, on_startup=on_startup, consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
