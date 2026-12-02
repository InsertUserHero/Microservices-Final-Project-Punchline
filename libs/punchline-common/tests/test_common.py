import asyncio

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from punchline_common.app import build_service_app
from punchline_common.auth import CurrentUser, require_admin, require_player
from punchline_common.config import BaseServiceSettings
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, Topics
from punchline_common.kafka import EventConsumer, EventProducer
from punchline_common.testing import TestKeys

keys = TestKeys()


def make_app():
    settings = BaseServiceSettings(service_name="demo-service", kafka_enabled=False)
    router = APIRouter(prefix="/api/demo")

    @router.get("/rooms/{code}")
    async def get_room(code: str, user: CurrentUser = Depends(require_player)):
        return {"code": code, "user": user.id}

    @router.get("/admin/secret")
    async def secret(user: CurrentUser = Depends(require_admin)):
        return {"ok": True}

    @router.get("/conflict")
    async def conflict():
        raise ApiError(409, "ALREADY_VOTED", "You already voted.")

    return build_service_app(
        settings, title="demo", api_prefix="/api/demo", routers=[router],
        verifier=keys.verifier(), use_mongo=False,
    )


def test_route_template_and_role_are_recorded():
    with TestClient(make_app()) as client:
        resp = client.get("/api/demo/rooms/QKZT", headers=keys.headers("player", sub="u_1"))
        assert resp.status_code == 200
        assert resp.json() == {"code": "QKZT", "user": "u_1"}
        assert "x-request-id" in resp.headers
        sent = client.app.state.producer.sent
    assert len(sent) == 1
    topic, key, value = sent[0]
    assert topic == Topics.METRICS_REQUESTS and key == "demo-service"
    payload = value["payload"]
    assert payload["route"] == "/api/demo/rooms/{code}"  # template, not /QKZT
    assert payload["status"] == 200 and payload["role"] == "player"


def test_health_is_not_recorded_and_unmatched_is():
    with TestClient(make_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/nope").status_code == 404
        sent = client.app.state.producer.sent
    assert [v["payload"]["route"] for _, _, v in sent] == ["unmatched"]


def test_auth_errors_use_standard_shape():
    with TestClient(make_app()) as client:
        missing = client.get("/api/demo/rooms/QKZT")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "UNAUTHENTICATED"
        assert missing.json()["error"]["request_id"]

        forbidden = client.get("/api/demo/admin/secret", headers=keys.headers("player"))
        assert forbidden.status_code == 403

        ok = client.get("/api/demo/admin/secret", headers=keys.headers("admin"))
        assert ok.status_code == 200

        expired = client.get("/api/demo/rooms/QKZT", headers=keys.headers("player", ttl=-10))
        assert expired.json()["error"]["code"] == "TOKEN_EXPIRED"

        refresh = client.get("/api/demo/rooms/QKZT", headers=keys.headers("player", typ="refresh"))
        assert refresh.status_code == 401

        conflict = client.get("/api/demo/conflict")
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "ALREADY_VOTED"


def test_docs_served_under_prefix():
    with TestClient(make_app()) as client:
        assert client.get("/api/demo/docs").status_code == 200
        assert client.get("/api/demo/openapi.json").status_code == 200


def test_envelope_round_trip():
    env = EventEnvelope.new("vote.cast", {"matchup_id": "g1-r1-m0"}, producer="input-service", room_code="QKZT")
    again = EventEnvelope.model_validate(env.to_json())
    assert again == env


def test_consumer_retries_then_dead_letters():
    producer = EventProducer("unused", client_id="t", enabled=False)
    consumer = EventConsumer(name="t", bootstrap="unused", topics=["x"], group_id="g",
                             producer=producer, enabled=False)
    calls = []

    async def flaky(event):
        calls.append(event.event_id)
        raise ValueError("boom")

    consumer.on("vote.cast", flaky)
    env = EventEnvelope.new("vote.cast", {}, producer="p", room_code="QKZT")
    asyncio.run(consumer.dispatch(env.to_json()))
    assert len(calls) == 3
    assert producer.sent[-1][0] == Topics.DLQ

    asyncio.run(consumer.dispatch(b"not json"))
    assert "unparseable" in producer.sent[-1][2]["error"]


@pytest.mark.parametrize("event_type", ["unknown.type"])
def test_consumer_ignores_unhandled_types(event_type):
    producer = EventProducer("unused", client_id="t", enabled=False)
    consumer = EventConsumer(name="t", bootstrap="unused", topics=["x"], group_id=None,
                             producer=producer, enabled=False)
    asyncio.run(consumer.dispatch(EventEnvelope.new(event_type, {}, producer="p").to_json()))
    assert producer.sent == []
