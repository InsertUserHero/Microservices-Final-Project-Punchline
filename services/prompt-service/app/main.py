from fastapi import FastAPI

from punchline_common.app import build_service_app

from .config import Settings
from .consumers import build_consumers
from .repository import PromptRepository
from .routes import internal, router


def create_app(settings: Settings | None = None, prompts=None, verifier=None) -> FastAPI:
    """`prompts` / `verifier` let tests run without MongoDB or auth-service."""
    settings = settings or Settings()

    async def on_startup(app: FastAPI) -> None:
        if prompts is not None:
            app.state.prompts = prompts
        else:
            app.state.prompts = PromptRepository(app.state.db)
            await app.state.prompts.ensure_indexes()

    return build_service_app(
        settings,
        title="Punchline prompt-service",
        api_prefix="/api/prompts",
        routers=[router, internal],
        verifier=verifier,
        use_mongo=prompts is None,
        on_startup=on_startup,
        consumers=build_consumers,
    )
# Run with: uvicorn app.main:create_app --factory
