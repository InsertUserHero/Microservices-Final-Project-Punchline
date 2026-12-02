from fastapi import FastAPI

from punchline_common.app import build_service_app
from punchline_common.auth import StaticKeyVerifier

from .config import Settings
from .repository import UserRepository
from .routes import internal, router
from .tokens import TokenIssuer, jwks_document, load_private_key


def create_app(settings: Settings | None = None, users=None) -> FastAPI:
    """`users` lets tests pass an in-memory repository instead of MongoDB."""
    settings = settings or Settings()
    private_key = load_private_key(settings)

    async def on_startup(app: FastAPI) -> None:
        app.state.issuer = TokenIssuer(private_key, settings)
        app.state.jwks = jwks_document(private_key)
        if users is not None:
            app.state.users = users
        else:
            app.state.users = UserRepository(app.state.db)
            await app.state.users.ensure_indexes()

    return build_service_app(
        settings,
        title="Punchline auth-service",
        api_prefix="/api/auth",
        routers=[router, internal],
        verifier=StaticKeyVerifier(private_key.public_key(), settings.jwt_issuer),
        use_mongo=users is None,
        on_startup=on_startup,
    )
# Run with: uvicorn app.main:create_app --factory
