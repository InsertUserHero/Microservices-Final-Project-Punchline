import asyncio

from fastapi import FastAPI

from punchline_common.app import build_service_app
from punchline_common.config import BaseServiceSettings
from punchline_common.events import Topics
from punchline_common.kafka import EventConsumer

from .cache import RoomCache
from .routes import router


class Settings(BaseServiceSettings):
    service_name: str = "input-service"


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    # Broadcast: every pod reads every partition from the start of retention, so a pod
    # added mid-game knows every running room before it reports ready.
    consumer = EventConsumer(
        name="input-cache", bootstrap=s.kafka_bootstrap,
        topics=[Topics.GAME_EVENTS, Topics.ANSWERS_SUBMITTED, Topics.VOTES_CAST],
        group_id=None, producer=app.state.producer, start_from="earliest", enabled=s.kafka_enabled,
    )
    cache: RoomCache = app.state.cache
    for event_type in ("room.created", "player.joined", "player.left", "game.started", "prompts.assigned",
                       "answering.closed", "voting.opened", "voting.closed", "game.over", "room.closed",
                       "answer.submitted", "vote.cast"):
        consumer.on(event_type, cache.apply)
    return [consumer]


async def cache_replayed(app: FastAPI) -> bool:
    return all(c.caught_up for c in app.state.consumers)


def create_app(settings: Settings | None = None, verifier=None) -> FastAPI:
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        app.state.cache = RoomCache()

        async def purge_loop():
            while True:
                await asyncio.sleep(600)
                app.state.cache.purge()

        app.state.purger = asyncio.create_task(purge_loop())

    async def on_shutdown(app: FastAPI) -> None:
        app.state.purger.cancel()

    return build_service_app(
        settings, title="Punchline input-service", api_prefix="/api/input", routers=[router],
        verifier=verifier, use_mongo=False, on_startup=on_startup, on_shutdown=on_shutdown,
        consumers=build_consumers, ready_checks=[cache_replayed],
    )
# Run with: uvicorn app.main:create_app --factory
