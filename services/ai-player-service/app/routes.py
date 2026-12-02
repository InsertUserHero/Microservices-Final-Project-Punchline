from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from punchline_common.auth import CurrentUser, require_admin, require_player, require_service
from punchline_common.errors import ApiError

from .personas import PERSONAS

router = APIRouter(prefix="/api/ai", tags=["ai"])
internal = APIRouter(prefix="/internal/ai", tags=["internal"])


class CreateBot(BaseModel):
    room_code: str = Field(min_length=4, max_length=4)
    persona: str | None = Field(default=None, max_length=40)


@internal.post("/players", status_code=201)
async def create_player(body: CreateBot, request: Request, _: CurrentUser = Depends(require_service)):
    """Called by room-service (inside its room lock), so this stays fast: no LLM call here.
    Picks a persona and nickname, gets a player token from auth-service and registers the bot."""
    registry = request.app.state.registry
    persona = registry.choose_persona(body.room_code, body.persona)
    nickname = registry.choose_nickname(body.room_code, persona)
    token = await request.app.state.auth.ai_token(nickname, persona.id)
    bot = await registry.add(body.room_code, token["user_id"], nickname, persona.id,
                             token["access_token"], token["expires_in"])
    return {"player_id": bot.player_id, "nickname": bot.nickname, "persona": bot.persona}


@internal.delete("/players/{player_id}", status_code=204)
async def delete_player(player_id: str, request: Request, _: CurrentUser = Depends(require_service)):
    if not await request.app.state.registry.remove(player_id):
        raise ApiError(404, "NOT_FOUND", "No AI player with that id.")


@router.get("/personas")
async def personas(_: CurrentUser = Depends(require_player)):
    return {"personas": [{"id": p.id, "name": p.name, "description": p.description} for p in PERSONAS.values()]}


@router.get("/admin/stats")
async def admin_stats(request: Request, _: CurrentUser = Depends(require_admin)):
    s = request.app.state
    return {
        "model": s.llm.model,
        "llm_enabled": s.llm.enabled,
        "llm": s.llm.stats.as_dict(),
        "answers": {"llm": s.answers.llm_answers, "canned": s.answers.canned_answers},
        "submitted": s.listener.submitted,
        "active_bots": s.registry.count(),
        "active_rooms": len(s.registry.rooms),
    }
