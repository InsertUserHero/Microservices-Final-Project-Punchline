"""ai-player-service: LLM-written answers and random votes for AI players.

room-service asks for a bot (POST /internal/ai/players); this service mints the bot a player
token, then follows game.events and answers and votes through input-service's public API,
passing exactly the same checks as a human."""

import logging

from fastapi import FastAPI

from punchline_common.app import build_service_app
from punchline_common.events import Topics
from punchline_common.kafka import EventConsumer

from .agents import AnswerAgent, RandomVoter
from .clients import AuthClient, InputClient
from .config import Settings
from .listener import GameEventListener
from .llm import from_settings
from .registry import AIPlayerRegistry
from .routes import internal, router

log = logging.getLogger(__name__)


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    consumer = EventConsumer(
        name="ai-player", bootstrap=s.kafka_bootstrap, topics=[Topics.GAME_EVENTS],
        group_id="ai-player-svc", producer=app.state.producer, start_from="latest", enabled=s.kafka_enabled,
    )
    for event_type in GameEventListener.HANDLED:
        consumer.on(event_type, app.state.listener.on_event)
    return [consumer]


def create_app(settings: Settings | None = None, *, verifier=None, llm=None, auth=None, input_client=None,
               use_mongo: bool = True) -> FastAPI:
    """Tests pass fake `llm` / `auth` / `input_client` and use_mongo=False."""
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        registry = AIPlayerRegistry(app.state.db)
        await registry.ensure_indexes()
        restored = await registry.load()
        app.state.registry = registry
        app.state.llm = llm or from_settings(settings)
        app.state.auth = auth or AuthClient(settings.auth_url, settings.service_token)
        app.state.input = input_client or InputClient(settings.input_url)
        app.state.answers = AnswerAgent(app.state.llm)
        app.state.listener = GameEventListener(registry, app.state.answers, RandomVoter(), app.state.input, settings)
        if not app.state.llm.enabled:
            log.warning("LLM_API_KEY is not set: AI players will use canned answers")
        log.info("restored %d AI players; model %s", restored, settings.llm_model)

    async def on_shutdown(app: FastAPI) -> None:
        await app.state.listener.shutdown()
        for client in (app.state.llm, app.state.auth, app.state.input):
            if hasattr(client, "close"):
                await client.close()

    return build_service_app(
        settings, title="Punchline ai-player-service", api_prefix="/api/ai",
        routers=[router, internal], verifier=verifier, use_mongo=use_mongo,
        on_startup=on_startup, on_shutdown=on_shutdown, consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
