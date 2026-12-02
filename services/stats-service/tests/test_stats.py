import asyncio
import time

from fastapi.testclient import TestClient

from app.aggregator import Bucket, EndpointAggregator, percentile
from app.main import Settings, build_consumers, create_app, parse_window
from punchline_common.events import EventEnvelope
from punchline_common.testing import TestKeys

keys = TestKeys()


def req(route="/api/rooms/{code}", status=200, ms=20.0, service="room-service", **kw):
    return {"service": service, "pod": "pod-1", "method": "GET", "route": route, "status": status,
            "latency_ms": ms, "role": "player", **kw}


def test_percentiles_from_histogram():
    b = Bucket()
    for ms in range(1, 101):          # 1..100 ms, uniform
        b.add(200, float(ms))
    assert 40 <= percentile(b, 0.5) <= 60
    assert 90 <= percentile(b, 0.95) <= 100
    assert percentile(b, 0.99) <= 100        # never above the slowest request
    assert percentile(Bucket(), 0.5) is None


def test_merging_buckets_is_exact_where_averaging_is_wrong():
    fast, slow = Bucket(), Bucket()
    for _ in range(99):
        fast.add(200, 4.0)
    slow.add(200, 4000.0)
    merged = Bucket()
    merged.merge(fast)
    merged.merge(slow)
    assert percentile(merged, 0.95) <= 5     # 95% of requests were 4 ms


def test_endpoint_rows_and_ws_counter():
    async def run():
        agg = EndpointAggregator(None)
        now = time.time()
        for _ in range(8):
            agg.add(req(), now)
        agg.add(req(status=404), now)
        agg.add(req(status=503, ms=900), now)
        agg.add(req(route="/ws/rooms/{code}", kind="ws", method="WS", status=101, service="realtime-service"), now)
        rows = await agg.endpoints(3600)
        room = next(r for r in rows if r["route"] == "/api/rooms/{code}")
        assert room["count"] == 10 and room["errors_4xx"] == 1 and room["errors_5xx"] == 1
        assert room["p50_ms"] <= 25 and room["max_ms"] == 900
        assert agg.ws_open == 1
        assert agg.pods_seen()["room-service"] == ["pod-1"]
        series = await agg.timeseries(3600, "room-service", None)
        assert series[-1]["count"] == 10
    asyncio.run(run())


def test_window_parsing():
    assert parse_window("15m") == 900 and parse_window("7d") == 604800
    for bad in ("0m", "8d", "abc"):
        try:
            parse_window(bad)
            assert False
        except Exception as e:
            assert getattr(e, "code", "") == "BAD_WINDOW"


def test_api_is_admin_only_and_reports_usage():
    with TestClient(create_app(Settings(kafka_enabled=False), verifier=keys.verifier(), use_mongo=False)) as c:
        consumer = build_consumers(c.app)[0]
        for _ in range(3):
            asyncio.run(consumer.dispatch(EventEnvelope.new("request.completed", req(), producer="room-service").to_json()))
        game = {"game_id": "g_1", "room_code": "QKZT", "ended_at": "2026-12-01T10:00:00Z", "length_s": 300,
                "audience": 4, "players": [{"id": "p1"}, {"id": "p2"}, {"id": "ai_1", "is_ai": True}]}
        asyncio.run(consumer.dispatch(EventEnvelope.new("game.over", game, producer="room", room_code="QKZT").to_json()))

        assert c.get("/api/stats/endpoints").status_code == 401
        assert c.get("/api/stats/endpoints", headers=keys.headers("player")).status_code == 403
        admin = keys.headers("admin")
        rows = c.get("/api/stats/endpoints?window=1h", headers=admin).json()["rows"]
        assert any(r["route"] == "/api/rooms/{code}" and r["count"] == 3 for r in rows)
        assert c.get("/api/stats/endpoints/room-service", headers=admin).json()["rows"][0]["count"] == 3
        assert c.get("/api/stats/endpoints?window=nope", headers=admin).status_code == 422
        live = c.get("/api/stats/live", headers=admin).json()
        assert live["active_rooms"] == 1
        assert live["client_error_rate"] == 0 and live["server_error_rate"] == 0   # 3 requests, all 200
        recent = c.get("/api/stats/games?window=7d", headers=admin).json()["recent"]
        assert recent[0]["ai_players"] == 1 and recent[0]["players"] == 3
        assert "services" in c.get("/api/stats/services", headers=admin).json()


def test_websocket_close_codes_are_not_errors():
    b = Bucket()
    b.add(1000, 5000.0)    # normal close
    b.add(1001, 100.0)     # going away
    b.add(503, 10.0)
    assert b.e5 == 1 and b.e4 == 0
