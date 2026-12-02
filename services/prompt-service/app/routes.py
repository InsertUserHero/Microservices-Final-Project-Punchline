from fastapi import APIRouter, Depends, Query, Request

from punchline_common.auth import CurrentUser, require_admin, require_player, require_service
from punchline_common.errors import ApiError

from .schemas import PromptIn, PromptOut, PromptUpdate, RandomPrompt

router = APIRouter(prefix="/api/prompts", tags=["prompts"])
internal = APIRouter(prefix="/internal/prompts", tags=["internal"])


def repo(request: Request):
    return request.app.state.prompts


# Static paths are declared before /{prompt_id} so they are not captured by it.

@router.get("/packs")
async def list_packs(request: Request, _: CurrentUser = Depends(require_player)):
    """Prompt packs a host can choose from."""
    return {"packs": await repo(request).packs()}


@router.get("")
async def search_prompts(
    request: Request,
    q: str | None = Query(None, max_length=100),
    pack: str | None = None,
    active: bool | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    _: CurrentUser = Depends(require_admin),
):
    docs, total = await repo(request).search(q, pack, active, page, size)
    return {"items": [PromptOut.from_doc(d) for d in docs], "page": page, "size": size, "total": total}


@router.post("", status_code=201)
async def add_prompt(body: PromptIn, request: Request, _: CurrentUser = Depends(require_admin)):
    return PromptOut.from_doc(await repo(request).create(body))


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str, request: Request, _: CurrentUser = Depends(require_admin)):
    doc = await repo(request).get(prompt_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Prompt not found.")
    return PromptOut.from_doc(doc)


@router.put("/{prompt_id}")
async def edit_prompt(prompt_id: str, body: PromptUpdate, request: Request, _: CurrentUser = Depends(require_admin)):
    doc = await repo(request).update(prompt_id, body)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Prompt not found.")
    return PromptOut.from_doc(doc)


@router.delete("/{prompt_id}")
async def deactivate_prompt(prompt_id: str, request: Request, _: CurrentUser = Depends(require_admin)):
    """Soft delete: the prompt stops being drawn but keeps its stats."""
    doc = await repo(request).deactivate(prompt_id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Prompt not found.")
    return PromptOut.from_doc(doc)


@internal.get("/random")
async def random_prompts(
    request: Request,
    count: int = Query(..., ge=1, le=50),
    pack: str | None = None,
    family_friendly: bool = False,
    exclude: str = Query("", description="comma-separated prompt ids this room has already seen"),
    _: CurrentUser = Depends(require_service),
):
    """Draw prompts for a round (room-service). May return fewer than `count` if the pack runs out."""
    excluded = [x for x in exclude.split(",") if x][:500]
    docs = await repo(request).random(count, pack, family_friendly, excluded)
    return {"prompts": [RandomPrompt(id=d["_id"], text=d["text"]) for d in docs]}
