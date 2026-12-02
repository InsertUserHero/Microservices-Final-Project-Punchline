"""build_service_app(): the FastAPI setup every service shares.

It wires up JSON logging, the Kafka producer, the token verifier, MongoDB, the
metrics middleware, the standard error handlers, /health and /ready, and serves
the interactive docs under the service's own prefix (/api/<name>/docs) so they
are reachable through the Gateway.
"""

import logging
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse

from .auth import JWKSVerifier, TokenVerifier
from .config import BaseServiceSettings
from .errors import install_error_handlers
from .kafka import EventConsumer, EventProducer
from .logging import configure_logging
from .metrics import MetricsMiddleware
from .mongo import close_client, get_database

log = logging.getLogger(__name__)

Hook = Callable[[FastAPI], Awaitable[None]]
ReadyCheck = Callable[[FastAPI], Awaitable[bool]]


def build_service_app(
    settings: BaseServiceSettings,
    *,
    title: str,
    api_prefix: str,
    routers: Iterable[APIRouter],
    verifier: TokenVerifier | None = None,
    use_mongo: bool = True,
    on_startup: Hook | None = None,
    on_shutdown: Hook | None = None,
    consumers: Callable[[FastAPI], list[EventConsumer]] | None = None,
    ready_checks: Iterable[ReadyCheck] = (),
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.service_name, settings.log_level)
        app.state.settings = settings
        app.state.verifier = verifier or JWKSVerifier(settings.jwks_url, settings.jwt_issuer)
        app.state.db = get_database(settings) if use_mongo else None

        producer = EventProducer(
            settings.kafka_bootstrap, client_id=settings.service_name, enabled=settings.kafka_enabled
        )
        await producer.start()
        app.state.producer = producer

        if on_startup:
            await on_startup(app)

        running: list[EventConsumer] = consumers(app) if consumers else []
        for consumer in running:
            await consumer.start()
        app.state.consumers = running
        log.info("%s started", settings.service_name)
        try:
            yield
        finally:
            for consumer in running:
                await consumer.stop()
            if on_shutdown:
                await on_shutdown(app)
            await producer.stop()
            if use_mongo:
                await close_client()

    app = FastAPI(
        title=title,
        lifespan=lifespan,
        docs_url=f"{api_prefix}/docs",
        openapi_url=f"{api_prefix}/openapi.json",
        redoc_url=None,
    )
    app.add_middleware(MetricsMiddleware, service=settings.service_name)
    install_error_handlers(app)

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok"}

    checks = list(ready_checks)

    @app.get("/ready", include_in_schema=False)
    async def ready():
        problems = []
        if not app.state.producer.ready:
            problems.append("kafka")
        if app.state.db is not None:
            try:
                await app.state.db.command("ping")
            except Exception:
                problems.append("mongodb")
        for check in checks:
            if not await check(app):
                problems.append(check.__name__)
        if problems:
            return JSONResponse({"status": "not ready", "failing": problems}, status_code=503)
        return {"status": "ready"}

    for router in routers:
        app.include_router(router)
    return app
