"""stats-service: the required administrative usage-statistics endpoints."""

import asyncio
import logging
import re

from fastapi import APIRouter, Depends, FastAPI, Query, Request

from punchline_common.app import build_service_app
from punchline_common.auth import CurrentUser, require_admin
from punchline_common.config import BaseServiceSettings
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, Topics
from punchline_common.kafka import EventConsumer

from .aggregator import EndpointAggregator
from .analytics import GameAnalytics, HealthProber, KafkaLagReader

log = logging.getLogger(__name__)


class Settings(BaseServiceSettings):
    service_name: str = "stats-service"
    mongodb_db: str = "stats"
    # name=url pairs whose /health is polled for the dashboard
    service_urls: str = ""
    flush_seconds: float = 15


def parse_window(window: str) -> int:
    m = re.fullmatch(r"(\d+)([mhd])", window)
    if not m:
        raise ApiError(422, "BAD_WINDOW", "Use a window like 15m, 1h or 7d.")
    seconds = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
    if not 60 <= seconds <= 7 * 86400:
        raise ApiError(422, "BAD_WINDOW", "The window must be between 1m and 7d.")
    return seconds


router = APIRouter(prefix="/api/stats", tags=["stats"], dependencies=[Depends(require_admin)])


@router.get("/endpoints")
async def endpoints(request: Request, window: str = "1h"):
    """The required per-endpoint statistics: count, req/s, 4xx, 5xx, p50/p95/p99 per service and route."""
    seconds = parse_window(window)
    return {"window": window, "rows": await request.app.state.agg.endpoints(seconds)}


@router.get("/endpoints/{service}")
async def endpoints_for(service: str, request: Request, window: str = "1h"):
    seconds = parse_window(window)
    return {"window": window, "service": service, "rows": await request.app.state.agg.endpoints(seconds, service)}


@router.get("/timeseries")
async def timeseries(request: Request, service: str | None = None, route: str | None = None, window: str = "1h"):
    """Request count and latency per minute (for charts)."""
    seconds = parse_window(window)
    return {"window": window, "service": service, "route": route,
            "points": await request.app.state.agg.timeseries(seconds, service, route)}


@router.get("/services")
async def services(request: Request):
    """Up/down from health probes, plus the pods seen sending traffic in the last 2 minutes."""
    pods = request.app.state.agg.pods_seen()
    health = request.app.state.prober.status
    names = sorted(set(pods) | set(health))
    return {"services": [{"service": n, "up": health.get(n, {}).get("up"),
                          "probe_ms": health.get(n, {}).get("latency_ms"),
                          "pods": pods.get(n, []), "pod_count": len(pods.get(n, []))} for n in names]}


@router.get("/games")
async def games(request: Request, window: str = "7d"):
    days = max(1, parse_window(window) // 86400)
    rows = await request.app.state.games.daily(days)
    total = {k: sum(r.get(k, 0) for r in rows) for k in ("games", "players", "ai_players", "audience", "total_length_s")}
    summary = {
        "games": total["games"],
        "avg_players": round(total["players"] / total["games"], 2) if total["games"] else None,
        "avg_length_s": round(total["total_length_s"] / total["games"], 1) if total["games"] else None,
        "ai_share": round(total["ai_players"] / total["players"], 3) if total["players"] else None,
        "audience": total["audience"],
    }
    return {"window": window, "summary": summary, "daily": rows, "recent": list(request.app.state.games.recent_games)}


@router.get("/live")
async def live(request: Request):
    agg = request.app.state.agg
    last5 = await agg.endpoints(300)
    count = sum(r["count"] for r in last5)
    e4 = sum(r["errors_4xx"] for r in last5)
    e5 = sum(r["errors_5xx"] for r in last5)
    return {
        "active_rooms": request.app.state.games.active(),
        "connected_sockets": agg.ws_open,
        "requests_per_s": round(count / 300, 2),
        "error_rate": round((e4 + e5) / count, 4) if count else 0,
        "client_error_rate": round(e4 / count, 4) if count else 0,   # 4xx
        "server_error_rate": round(e5 / count, 4) if count else 0,   # 5xx
        "game_events_per_s": request.app.state.games.events_per_s(),
    }


@router.get("/kafka")
async def kafka(request: Request):
    reader = request.app.state.kafka
    return {"latest": reader.latest, "history": list(reader.history)}


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings

    async def on_request(event: EventEnvelope) -> None:
        app.state.agg.add(event.payload, event.occurred_at.timestamp())

    consumer = EventConsumer(
        name="stats", bootstrap=s.kafka_bootstrap, topics=[Topics.METRICS_REQUESTS, Topics.GAME_EVENTS],
        group_id="stats-svc", producer=app.state.producer, start_from="earliest", enabled=s.kafka_enabled,
    )
    consumer.on("request.completed", on_request)
    for t in ("room.created", "game.started", "round.started", "voting.opened", "game.over", "room.closed"):
        consumer.on(t, app.state.games.on_event)
    return [consumer]


def parse_urls(raw: str) -> dict[str, str]:
    pairs = [p.split("=", 1) for p in raw.split(",") if "=" in p]
    return {k.strip(): v.strip() for k, v in pairs}


def create_app(settings: Settings | None = None, verifier=None, use_mongo: bool = True) -> FastAPI:
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        app.state.agg = EndpointAggregator(app.state.db)
        await app.state.agg.ensure_indexes()
        app.state.games = GameAnalytics(app.state.db)
        app.state.prober = HealthProber(parse_urls(settings.service_urls))
        app.state.kafka = KafkaLagReader(settings.kafka_bootstrap)

        async def flusher():
            while True:
                await asyncio.sleep(settings.flush_seconds)
                try:
                    await app.state.agg.flush()
                except Exception:
                    log.exception("flush failed")

        app.state.tasks = [asyncio.create_task(flusher()), asyncio.create_task(app.state.prober.run())]
        if settings.kafka_enabled:
            app.state.tasks.append(asyncio.create_task(app.state.kafka.run()))

    async def on_shutdown(app: FastAPI) -> None:
        for task in app.state.tasks:
            task.cancel()
        try:
            await app.state.agg.flush(now=1e12)   # write the current minute too
        except Exception:
            log.warning("final flush failed", exc_info=True)

    return build_service_app(
        settings, title="Punchline stats-service", api_prefix="/api/stats", routers=[router],
        verifier=verifier, use_mongo=use_mongo, on_startup=on_startup, on_shutdown=on_shutdown,
        consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
