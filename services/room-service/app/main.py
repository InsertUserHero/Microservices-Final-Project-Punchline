import logging

from fastapi import FastAPI

from punchline_common.app import build_service_app
from punchline_common.events import Topics
from punchline_common.http import ServiceClient
from punchline_common.kafka import EventConsumer

from .config import Settings
from .engine import GameEngine
from .routes import internal, router
from .store import RoomStore

log = logging.getLogger(__name__)


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    engine: GameEngine = app.state.engine
    consumer = EventConsumer(
        name="room-input", bootstrap=s.kafka_bootstrap,
        topics=[Topics.ANSWERS_SUBMITTED, Topics.VOTES_CAST, Topics.MATCHUP_RESULTS],
        group_id="room-svc", producer=app.state.producer, start_from="latest", enabled=s.kafka_enabled,
    )
    consumer.on("answer.submitted", engine.on_answer)
    consumer.on("vote.cast", engine.on_vote)
    consumer.on("matchup.result", engine.on_result)
    return [consumer]


def create_app(settings: Settings | None = None, *, prompts=None, ai=None, verifier=None,
               use_mongo: bool = True) -> FastAPI:
    """Tests pass fake `prompts` / `ai` clients and use_mongo=False."""
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        store = RoomStore(app.state.db)
        await store.ensure_indexes()
        prompt_client = prompts or ServiceClient(settings.prompt_url, settings.service_token, name="prompt-service")
        ai_client = ai
        if ai_client is None and settings.ai_url:
            ai_client = ServiceClient(settings.ai_url, settings.service_token, name="ai-player-service", timeout=10)
        app.state.engine = GameEngine(store, app.state.producer, settings, prompt_client, ai_client)
        rooms = await store.load_active()
        timers = await app.state.engine.resume_timers()
        orphans = await app.state.engine.expire_orphans()
        log.info("resumed %d active rooms and %d timers; gave %d idle rooms an expiry", rooms, timers, orphans)

    async def on_shutdown(app: FastAPI) -> None:
        for client in (app.state.engine.prompts, app.state.engine.ai):
            if hasattr(client, "close"):
                await client.close()

    return build_service_app(
        settings, title="Punchline room-service", api_prefix="/api/rooms",
        routers=[router, internal], verifier=verifier, use_mongo=use_mongo,
        on_startup=on_startup, on_shutdown=on_shutdown, consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
