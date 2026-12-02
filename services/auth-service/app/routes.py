import jwt
from fastapi import APIRouter, Depends, Query, Request

from punchline_common.auth import (
    CurrentUser,
    get_current_user,
    require_admin,
    require_service,
)
from punchline_common.errors import ApiError

from .passwords import DUMMY_HASH, hash_password, verify_password
from .schemas import AiTokenRequest, Credentials, GuestRequest, RefreshRequest, RoleChange, UserOut

router = APIRouter(prefix="/api/auth", tags=["auth"])
internal = APIRouter(prefix="/internal/auth", tags=["internal"])


def _user_out(doc: dict) -> dict:
    return UserOut(id=doc["_id"], username=doc["username"], nickname=doc["username"], role=doc["role"]).model_dump()


@router.post("/register", status_code=201)
async def register(body: Credentials, request: Request):
    """Create an account and return tokens. 409 if the username is taken."""
    users = request.app.state.users
    if await users.by_username(body.username):
        raise ApiError(409, "USERNAME_TAKEN", "That username is taken.")
    user = await users.create(body.username, await hash_password(body.password))
    return {**request.app.state.issuer.user_tokens(user), "user": _user_out(user)}


@router.post("/login")
async def login(body: Credentials, request: Request):
    user = await request.app.state.users.by_username(body.username)
    ok = await verify_password(body.password, user["password_hash"] if user else DUMMY_HASH)
    if not user or not ok:
        raise ApiError(401, "INVALID_CREDENTIALS", "Wrong username or password.")
    return {**request.app.state.issuer.user_tokens(user), "user": _user_out(user)}


@router.post("/guest")
async def guest(body: GuestRequest, request: Request):
    """A short-lived player token with just a nickname. Nothing is stored."""
    return request.app.state.issuer.guest(body.nickname)


@router.post("/refresh")
async def refresh(body: RefreshRequest, request: Request):
    try:
        claims = await request.app.state.verifier.verify(body.refresh_token)
    except jwt.InvalidTokenError as exc:
        raise ApiError(401, "INVALID_TOKEN", "The refresh token is not valid.") from exc
    if claims.get("typ") != "refresh":
        raise ApiError(401, "INVALID_TOKEN", "Use a refresh token.")
    user = await request.app.state.users.by_id(claims["sub"])
    if not user:
        raise ApiError(401, "INVALID_TOKEN", "That account no longer exists.")
    return request.app.state.issuer.access_for_user(user)  # picks up role changes


@router.get("/me")
async def me(request: Request, user: CurrentUser = Depends(get_current_user)):
    if user.is_guest or user.is_ai or user.role == "service":
        return UserOut(id=user.id, nickname=user.nickname, role=user.role,
                       is_guest=user.is_guest, is_ai=user.is_ai).model_dump()
    doc = await request.app.state.users.by_id(user.id)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "Account not found.")
    return _user_out(doc)


@router.get("/.well-known/jwks.json")
async def jwks(request: Request):
    """Public key other services use to verify tokens locally."""
    return request.app.state.jwks


@router.get("/admin/users")
async def list_users(
    request: Request,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    _: CurrentUser = Depends(require_admin),
):
    docs, total = await request.app.state.users.page(page, size)
    return {"items": [_user_out(d) for d in docs], "page": page, "size": size, "total": total}


@router.patch("/admin/users/{user_id}/role")
async def change_role(user_id: str, body: RoleChange, request: Request, _: CurrentUser = Depends(require_admin)):
    doc = await request.app.state.users.set_role(user_id, body.role)
    if not doc:
        raise ApiError(404, "NOT_FOUND", "User not found.")
    return _user_out(doc)


@internal.post("/ai-token")
async def ai_token(body: AiTokenRequest, request: Request, _: CurrentUser = Depends(require_service)):
    """Player token for an AI player (is_ai: true). Called by ai-player-service."""
    return request.app.state.issuer.ai_player(body.nickname, body.persona)
