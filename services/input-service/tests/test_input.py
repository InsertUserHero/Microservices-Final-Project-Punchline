import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import Settings, create_app
from punchline_common.events import EventEnvelope, Topics
from punchline_common.testing import TestKeys

keys = TestKeys()
CODE = "QKZT"


def iso(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def feed(app, event_type, payload):
    asyncio.run(app.state.cache.apply(EventEnvelope.new(event_type, payload, producer="room", room_code=CODE)))


def setup(app, answer_in=30):
    feed(app, "room.created", {"host_id": "host"})
    for pid in ("p1", "p2", "p3"):
        feed(app, "player.joined", {"id": pid, "nickname": pid, "is_ai": False, "role": "player"})
    feed(app, "game.started", {"game_id": "g_1"})
    feed(app, "prompts.assigned", {"round": 1, "answer_deadline": iso(answer_in), "matchups": [
        {"matchup_id": "g_1-r1-m0", "player_a": "p1", "player_b": "p2"},
        {"matchup_id": "g_1-r1-m1", "player_a": "p2", "player_b": "p3"},
        {"matchup_id": "g_1-r1-m2", "player_a": "p3", "player_b": "p1"}]})


def client():
    return TestClient(create_app(Settings(kafka_enabled=False), verifier=keys.verifier()))


def test_answers():
    with client() as c:
        setup(c.app)
        body = {"room_code": CODE, "matchup_id": "g_1-r1-m0", "text": "  a   funny answer "}
        assert c.post("/api/input/answers", json=body, headers=keys.headers(sub="p3")).status_code == 403
        r = c.post("/api/input/answers", json=body, headers=keys.headers(sub="p1"))
        assert r.status_code == 202, r.text
        assert c.post("/api/input/answers", json=body, headers=keys.headers(sub="p1")).status_code == 409
        topic, key, value = next(x for x in c.app.state.producer.sent if x[0] == Topics.ANSWERS_SUBMITTED)
        assert topic == Topics.ANSWERS_SUBMITTED and key == CODE and value["payload"]["text"] == "a funny answer"
        long = {**body, "text": "x" * 81}
        assert c.post("/api/input/answers", json=long, headers=keys.headers(sub="p2")).status_code == 422
        status = c.get(f"/api/input/answers/{CODE}/status", headers=keys.headers(sub="host")).json()
        assert {r["player_id"]: r["answered"] for r in status["players"]}["p1"] == 1
        assert c.get(f"/api/input/answers/{CODE}/status", headers=keys.headers(sub="p1")).status_code == 403
        feed(c.app, "answering.closed", {"round": 1, "missing": []})
        late = {**body, "matchup_id": "g_1-r1-m1"}
        assert c.post("/api/input/answers", json=late, headers=keys.headers(sub="p2")).status_code == 410


def test_answer_deadline_enforced_without_close_event():
    with client() as c:
        setup(c.app, answer_in=-5)
        body = {"room_code": CODE, "matchup_id": "g_1-r1-m0", "text": "too late"}
        assert c.post("/api/input/answers", json=body, headers=keys.headers(sub="p1")).status_code == 410


def test_votes():
    with client() as c:
        setup(c.app)
        feed(c.app, "player.joined", {"id": "aud", "nickname": "aud", "is_ai": False, "role": "audience"})
        feed(c.app, "voting.opened", {"matchup_id": "g_1-r1-m0", "eligible_voters": ["p3", "aud"],
                                      "vote_deadline": iso(20)})
        vote = {"room_code": CODE, "matchup_id": "g_1-r1-m0", "answer_slot": "A"}
        own = c.post("/api/input/votes", json=vote, headers=keys.headers(sub="p1"))
        assert own.status_code == 403 and own.json()["error"]["code"] == "OWN_MATCHUP"
        assert c.post("/api/input/votes", json=vote, headers=keys.headers(sub="stranger")).status_code == 403
        assert c.post("/api/input/votes", json=vote, headers=keys.headers(sub="aud")).status_code == 202
        assert c.post("/api/input/votes", json=vote, headers=keys.headers(sub="aud")).status_code == 409
        # a vote seen by another pod (arrives via Kafka) also blocks a double vote here
        feed(c.app, "vote.cast", {"matchup_id": "g_1-r1-m0", "voter_id": "p3", "answer_slot": "B"})
        assert c.post("/api/input/votes", json=vote, headers=keys.headers(sub="p3")).status_code == 409
        count = c.get("/api/input/votes/g_1-r1-m0/count", headers=keys.headers(sub="host")).json()
        assert count == {"matchup_id": "g_1-r1-m0", "votes": 2, "eligible": 2}
        feed(c.app, "voting.closed", {"matchup_id": "g_1-r1-m0"})
        assert c.post("/api/input/votes", json=vote, headers=keys.headers(sub="p2")).status_code == 410
        assert c.post("/api/input/votes", json={**vote, "room_code": "NOPE"}, headers=keys.headers()).status_code == 404
