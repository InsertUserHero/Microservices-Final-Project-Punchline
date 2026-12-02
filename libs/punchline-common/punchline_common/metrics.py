"""Per-endpoint usage statistics: the core of the usage-statistics requirement.

MetricsMiddleware wraps every HTTP request, then fire-and-forget publishes a
request.completed event (service, route template, status, latency, role) to the
metrics.requests topic. stats-service aggregates these.

It is plain ASGI middleware (not BaseHTTPMiddleware) so it adds almost no overhead.
"""

import os
import socket
import time
import uuid

from .events import EventEnvelope, RequestCompleted, Topics

POD_NAME = os.environ.get("POD_NAME") or socket.gethostname()
SKIP_PATHS = {"/health", "/ready"}


def build_request_event(
    *, service: str, method: str, route: str, status: int, latency_ms: float, role: str, kind: str = "http"
) -> EventEnvelope:
    payload = RequestCompleted(
        service=service,
        pod=POD_NAME,
        kind=kind,
        method=method,
        route=route,
        status=status,
        latency_ms=round(latency_ms, 2),
        role=role,
    )
    return EventEnvelope.new("request.completed", payload, producer=service)


def record_ws_event(app, *, service: str, route: str, status: int, latency_ms: float, role: str, method: str) -> None:
    """For websocket connect/disconnect (HTTP middleware never sees websockets)."""
    producer = getattr(app.state, "producer", None)
    if producer is None:
        return
    event = build_request_event(
        service=service, method=method, route=route, status=status,
        latency_ms=latency_ms, role=role, kind="ws",
    )
    producer.send_nowait(Topics.METRICS_REQUESTS, event, key=service)


class MetricsMiddleware:
    def __init__(self, app, service: str):
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in SKIP_PATHS:
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})
        headers = dict(scope.get("headers") or [])
        request_id = headers.get(b"x-request-id", b"").decode() or uuid.uuid4().hex[:16]
        state["request_id"] = request_id

        status = 500
        start = time.perf_counter()

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            self._record(scope, status, (time.perf_counter() - start) * 1000)

    def _record(self, scope, status: int, latency_ms: float) -> None:
        app = scope.get("app")
        producer = getattr(getattr(app, "state", None), "producer", None)
        if producer is None:
            return
        route = scope.get("route")
        template = getattr(route, "path", None)
        if template is None:
            # Plain Starlette routes (e.g. the /docs page) carry no template; a 404 is never a route.
            template = scope["path"] if status != 404 else "unmatched"
        event = build_request_event(
            service=self.service,
            method=scope["method"],
            route=template,
            status=status,
            latency_ms=latency_ms,
            role=scope.get("state", {}).get("role", "anonymous"),
        )
        producer.send_nowait(Topics.METRICS_REQUESTS, event, key=self.service)
