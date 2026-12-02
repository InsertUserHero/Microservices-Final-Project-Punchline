"""Live game leaderboards (from scores.updated) and all-time totals (from game.over).

Every write is idempotent: game totals are $set from the event's absolute total, and
all-time totals are updated once per game, guarded by a unique games_done record."""

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from punchline_common.app import build_service_app
from punchline_common.auth import CurrentUser, require_player
from punchline_common.config import BaseServiceSettings
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, Topics
from punchline_common.kafka import EventConsumer


class Settings(BaseServiceSettings):
    service_name: str = "leaderboard-service"
    mongodb_db: str = "leaderboard"


def ranked(rows: list[dict], key: str) -> list[dict]:
    rank, last = 0, None
    for i, row in enumerate(rows):
        if row[key] != last:
            rank, last = i + 1, row[key]
        row["rank"] = rank
    return rows


class LeaderboardRepository:
    def __init__(self, db):
        self.db = db

    async def ensure_indexes(self) -> None:
        await self.db.game_scores.create_index([("game_id", ASCENDING), ("player_id", ASCENDING)], unique=True)
        await self.db.game_scores.create_index([("game_id", ASCENDING), ("total", DESCENDING)])
        await self.db.player_totals.create_index([("total_points", DESCENDING)])

    async def set_game_score(self, game_id: str, room_code: str | None, player_id: str, nickname: str, total: int):
        await self.db.game_scores.update_one(
            {"game_id": game_id, "player_id": player_id},
            {"$set": {"total": total, "nickname": nickname, "room_code": room_code}}, upsert=True)

    async def record_game(self, game: dict) -> bool:
        try:
            await self.db.games_done.insert_one({"_id": game["game_id"]})
        except DuplicateKeyError:
            return False                    # this game was already counted
        winners = set(game.get("winner_ids") or [])
        for row in game["standings"]:
            await self.db.player_totals.update_one(
                {"_id": row["player_id"]},
                {"$set": {"nickname": row["nickname"], "is_ai": row.get("is_ai", False)},
                 "$inc": {"games_played": 1, "wins": int(row["player_id"] in winners),
                          "total_points": row["score"]}},
                upsert=True)
        return True

    async def game(self, game_id: str) -> list[dict]:
        cursor = self.db.game_scores.find({"game_id": game_id}, {"_id": 0}).sort("total", DESCENDING)
        return [d async for d in cursor]

    async def alltime(self, limit: int, include_ai: bool, registered_only: bool = False) -> list[dict]:
        query: dict = {} if include_ai else {"is_ai": {"$ne": True}}
        if registered_only:
            query["_id"] = {"$regex": "^u_"}    # registered accounts; guests are g_, AI players ai_
        cursor = self.db.player_totals.find(query).sort("total_points", DESCENDING).limit(limit)
        return [d async for d in cursor]

    async def player(self, player_id: str) -> tuple[dict | None, int]:
        doc = await self.db.player_totals.find_one({"_id": player_id})
        if not doc:
            return None, 0
        better = await self.db.player_totals.count_documents({"total_points": {"$gt": doc["total_points"]}})
        return doc, better + 1


router = APIRouter(prefix="/api/leaderboard", tags=["leaderboard"])


def totals_row(doc: dict) -> dict:
    return {"player_id": doc["_id"], "nickname": doc.get("nickname"), "is_ai": doc.get("is_ai", False),
            "games_played": doc.get("games_played", 0), "wins": doc.get("wins", 0),
            "total_points": doc.get("total_points", 0)}


@router.get("/games/{game_id}")
async def game_board(game_id: str, request: Request, _: CurrentUser = Depends(require_player)):
    rows = await request.app.state.repo.game(game_id)
    return {"game_id": game_id, "players": ranked(rows, "total")}


@router.get("/alltime")
async def alltime(request: Request, limit: int = Query(20, ge=1, le=100), include_ai: bool = False,
                  registered_only: bool = False):
    """Public all-time top players. registered_only=true leaves out guests (and AI players)."""
    rows = [totals_row(d) for d in await request.app.state.repo.alltime(limit, include_ai, registered_only)]
    return {"players": ranked(rows, "total_points")}


@router.get("/players/{player_id}")
async def player(player_id: str, request: Request, _: CurrentUser = Depends(require_player)):
    doc, rank = await request.app.state.repo.player(player_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "No finished games for that player yet.")
    return {**totals_row(doc), "rank": rank}


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    repo = app.state.repo

    async def on_score(event: EventEnvelope) -> None:
        p = event.payload
        await repo.set_game_score(p["game_id"], event.room_code, p["player_id"], p["nickname"], p["total"])

    async def on_game_over(event: EventEnvelope) -> None:
        await repo.record_game(event.payload)

    consumer = EventConsumer(
        name="leaderboard", bootstrap=s.kafka_bootstrap, topics=[Topics.SCORES_UPDATED, Topics.GAME_EVENTS],
        group_id="leaderboard-svc", producer=app.state.producer, start_from="earliest", enabled=s.kafka_enabled,
    )
    consumer.on("score.updated", on_score)
    consumer.on("game.over", on_game_over)
    return [consumer]


def create_app(settings: Settings | None = None, verifier=None, repo=None) -> FastAPI:
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        if repo is not None:
            app.state.repo = repo
        else:
            app.state.repo = LeaderboardRepository(app.state.db)
            await app.state.repo.ensure_indexes()

    return build_service_app(
        settings, title="Punchline leaderboard-service", api_prefix="/api/leaderboard", routers=[router],
        verifier=verifier, use_mongo=repo is None, on_startup=on_startup, consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
