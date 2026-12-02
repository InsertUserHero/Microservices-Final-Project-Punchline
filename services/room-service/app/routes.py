from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from punchline_common.auth import CurrentUser, require_admin, require_player, require_service
from punchline_common.errors import ApiError

from .config import RoomSettings, SettingsPatch

router = APIRouter(prefix="/api/rooms", tags=["rooms"])
internal = APIRouter(prefix="/internal/rooms", tags=["internal"])


class AiRequest(BaseModel):
    persona: str | None = None


def engine(request: Request):
    return request.app.state.engine


def get_room(request: Request, code: str) -> dict:
    room = engine(request).store.get(code)
    if room is None:
        raise ApiError(404, "ROOM_NOT_FOUND", f"Room {code.upper()} does not exist.")
    return room


# Static admin paths come before /{code} so they are not captured by it.

@router.get("/admin/active")
async def active_rooms(request: Request, _: CurrentUser = Depends(require_admin)):
    rooms = engine(request).store.rooms.values()
    return {"rooms": [
        {"room_code": r["room_code"], "phase": r["phase"], "players": len(r["players"]),
         "audience": len(r["audience"]), "round": (r.get("game") or {}).get("round", 0),
         "created_at": r.get("created_at")}
        for r in rooms
    ]}


@router.get("/admin/games")
async def finished_games(
    request: Request, page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=100),
    _: CurrentUser = Depends(require_admin),
):
    games, total = await engine(request).store.recent_games(page, size)
    return {"items": games, "page": page, "size": size, "total": total}


@router.get("/history/me")
async def my_games(request: Request, limit: int = Query(20, ge=1, le=50),
                   user: CurrentUser = Depends(require_player)):
    """Finished games the caller played in, newest first (summaries)."""
    return {"games": await engine(request).store.games_for_player(user.id, limit)}


@router.get("/history/{game_id}")
async def game_details(game_id: str, request: Request, user: CurrentUser = Depends(require_player)):
    """One finished game with every prompt, answer, author, vote count and score.
    Only for people who played in it (or admins)."""
    game = await engine(request).store.get_game(game_id)
    if game is None:
        raise ApiError(404, "GAME_NOT_FOUND", "No finished game with that id.")
    if user.role != "admin" and not any(p["id"] == user.id for p in game["players"]):
        raise ApiError(403, "NOT_YOUR_GAME", "You can only see games you played in.")
    return game


@router.post("", status_code=201)
async def create_room(request: Request, settings: RoomSettings | None = None,
                      user: CurrentUser = Depends(require_player)):
    """Create a room. The caller becomes its host (the host screen, not a player)."""
    room = await engine(request).create_room(user, settings or RoomSettings())
    return {"room_code": room["room_code"], "host_id": room["host_id"], "settings": room["settings"]}


@router.get("/{code}")
async def room_snapshot(code: str, request: Request, _: CurrentUser = Depends(require_player)):
    return engine(request).public_snapshot(get_room(request, code))


@router.post("/{code}/join")
async def join_room(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    """Join as a player (lobby, fewer than 8 players) or as audience (otherwise)."""
    return await engine(request).join(code, user)


@router.post("/{code}/leave", status_code=204)
async def leave_room(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    await engine(request).leave(code, user.id)


@router.patch("/{code}/settings")
async def change_settings(code: str, patch: SettingsPatch, request: Request,
                          user: CurrentUser = Depends(require_player)):
    return {"settings": await engine(request).update_settings(code, user, patch)}


@router.post("/{code}/start")
async def start_game(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    """Host only. Tops up with AI players per ai_fill, then starts (3+ players)."""
    return await engine(request).start(code, user)


@router.post("/{code}/close", status_code=204)
async def close_room(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    """Host only, before or after a game: closes the room and disconnects everyone."""
    await engine(request).close(code, user)


@router.post("/{code}/rematch")
async def rematch(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    return await engine(request).start(code, user, rematch=True)


@router.post("/{code}/skip", status_code=204)
async def skip_timer(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    await engine(request).skip(code, user)


@router.post("/{code}/kick/{player_id}", status_code=204)
async def kick_player(code: str, player_id: str, request: Request, user: CurrentUser = Depends(require_player)):
    await engine(request).kick(code, user, player_id)


@router.post("/{code}/ai-players", status_code=201)
async def add_ai_player(code: str, request: Request, body: AiRequest | None = None,
                        user: CurrentUser = Depends(require_player)):
    return await engine(request).add_ai_player(code, user, (body or AiRequest()).persona)


@router.get("/{code}/my-prompts")
async def my_prompts(code: str, request: Request, user: CurrentUser = Depends(require_player)):
    return {"prompts": engine(request).my_prompts(get_room(request, code), user.id)}


@internal.get("/{code}/snapshot")
async def internal_snapshot(code: str, request: Request, _: CurrentUser = Depends(require_service)):
    """Full snapshot (authors, eligible voters, audience) for realtime-service."""
    return engine(request).internal_snapshot(get_room(request, code))
