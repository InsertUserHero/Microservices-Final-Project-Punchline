import asyncio
import logging
import time

from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket, WebSocketDisconnect

from punchline_common.app import build_service_app
from punchline_common.auth import CurrentUser, require_admin, user_from_token
from punchline_common.config import BaseServiceSettings
from punchline_common.errors import ApiError
from punchline_common.events import Topics
from punchline_common.http import ServiceClient
from punchline_common.kafka import EventConsumer
from punchline_common.metrics import POD_NAME, record_ws_event

from .hub import Conn, Hub

log = logging.getLogger(__name__)
WS_ROUTE = "/ws/rooms/{code}"
PING_SECONDS = 25


class Settings(BaseServiceSettings):
    service_name: str = "realtime-service"
    room_url: str = "http://room-service:8000"


router = APIRouter(prefix="/api/realtime", tags=["realtime"])
ws_router = APIRouter()


@router.get("/admin/connections")
async def connections(request: Request, _: CurrentUser = Depends(require_admin)):
    """Open sockets per room on this pod."""
    rooms = request.app.state.hub.connections()
    return {"pod": POD_NAME, "rooms": rooms, "total": sum(r["sockets"] for r in rooms.values())}


@ws_router.websocket(WS_ROUTE)
async def room_socket(ws: WebSocket, code: str, token: str = "", view: str = ""):
    """Server-to-client game stream. Connect after joining the room over REST.
    `view` is "host" (the projector screen) or "player" (a phone); it decides the role when the
    host's own account has also joined as a player."""
    app = ws.app
    started = time.perf_counter()
    code = code.upper()
    try:
        user = await user_from_token(app.state.verifier, token)
    except ApiError:
        await ws.close(code=4401)
        return
    try:
        snapshot = await app.state.rooms.get(f"/internal/rooms/{code}/snapshot")
    except ApiError:
        await ws.close(code=4404)
        return
    hub: Hub = app.state.hub
    role = hub.role_in(snapshot, user.id, view)
    if role is None:
        await ws.close(code=4403)            # join the room over REST first
        return

    await ws.accept()
    conn = Conn(ws=ws, user=user, role=role)
    state = hub.attach(conn, snapshot)
    settings = app.state.settings
    record_ws_event(app, service=settings.service_name, route=WS_ROUTE, method="WS", status=101,
                    latency_ms=(time.perf_counter() - started) * 1000, role=user.role)
    await ws.send_json({"type": "snapshot", "seq": snapshot["room_seq"],
                        "data": hub.personal_snapshot(snapshot, state, conn)})

    async def pinger():
        while True:
            await asyncio.sleep(PING_SECONDS)
            await ws.send_json({"type": "ping", "seq": None, "data": {}})

    ping_task = asyncio.create_task(pinger())
    close_code = 1000
    try:
        while True:
            await ws.receive_text()           # clients only send {"type": "pong"}
    except WebSocketDisconnect as exc:
        close_code = exc.code
    except Exception:
        close_code = 1011
    finally:
        ping_task.cancel()
        hub.detach(code, conn)
        record_ws_event(app, service=settings.service_name, route=WS_ROUTE, method="WS_CLOSE",
                        status=close_code, latency_ms=(time.perf_counter() - started) * 1000, role=user.role)


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    hub: Hub = app.state.hub
    consumer = EventConsumer(
        name="realtime", bootstrap=s.kafka_bootstrap,
        topics=[Topics.GAME_EVENTS, Topics.ANSWERS_SUBMITTED, Topics.VOTES_CAST, Topics.MATCHUP_RESULTS],
        group_id=None, producer=app.state.producer, start_from="latest", enabled=s.kafka_enabled,
    )
    for t in ("player.joined", "player.left", "room.settings_changed", "game.started", "round.started",
              "prompts.assigned", "answer.submitted", "answering.closed", "voting.opened", "vote.cast",
              "voting.closed", "matchup.result", "matchup.revealed", "round.ended", "game.over", "room.closed"):
        consumer.on(t, hub.on_event)
    return [consumer]


def create_app(settings: Settings | None = None, verifier=None, rooms=None) -> FastAPI:
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        app.state.hub = Hub()
        app.state.rooms = rooms or ServiceClient(settings.room_url, settings.service_token, name="room-service")

    async def on_shutdown(app: FastAPI) -> None:
        if hasattr(app.state.rooms, "close"):
            await app.state.rooms.close()

    return build_service_app(
        settings, title="Punchline realtime-service", api_prefix="/api/realtime", routers=[router, ws_router],
        verifier=verifier, use_mongo=False, on_startup=on_startup, on_shutdown=on_shutdown,
        consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
