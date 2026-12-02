import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import Settings, create_app
from punchline_common.events import EventEnvelope
from punchline_common.testing import TestKeys

keys = TestKeys()
CODE = "QKZT"

SNAPSHOT = {
    "room_code": CODE, "phase": "LOBBY", "host_id": "host", "room_seq": 3, "settings": {},
    "players": [{"id": "p1", "nickname": "Pat"}, {"id": "p2", "nickname": "Sam"}, {"id": "p3", "nickname": "Lee"}],
    "audience": [{"id": "aud", "nickname": "Viewer"}], "matchups": [], "current_matchup": None,
    "standings": [], "round": 0, "deadline": None,
}


class FakeRooms:
    async def get(self, path):
        from punchline_common.errors import ApiError
        if CODE not in path:
            raise ApiError(502, "UPSTREAM_ERROR", "404")
        return SNAPSHOT


def ev(app, t, payload, seq=None):
    loop = app.state.loop
    event = EventEnvelope.new(t, payload, producer="room", room_code=CODE, room_seq=seq)
    asyncio.run_coroutine_threadsafe(app.state.hub.on_event(event), loop).result(2)


@pytest.fixture
def client():
    app = create_app(Settings(kafka_enabled=False), verifier=keys.verifier(), rooms=FakeRooms())

    @app.get("/_loop")
    async def grab_loop():
        app.state.loop = asyncio.get_running_loop()
        return {}

    with TestClient(app) as c:
        c.get("/_loop")
        yield c


def connect(client, sub, code=CODE):
    return client.websocket_connect(f"/ws/rooms/{code}?token={keys.token(sub=sub)}")


def test_rejects_bad_token_strangers_and_unknown_rooms(client):
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(f"/ws/rooms/{CODE}?token=garbage"):
            pass
    assert e.value.code == 4401
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(client, "stranger"):
            pass
    assert e.value.code == 4403
    with pytest.raises(WebSocketDisconnect) as e:
        with connect(client, "p1", code="ZZZZ"):
            pass
    assert e.value.code == 4404


def test_game_messages_are_personal(client):
    with connect(client, "p1") as p1, connect(client, "aud") as aud, connect(client, "host") as host:
        assert p1.receive_json()["data"]["your_role"] == "player"
        assert aud.receive_json()["data"]["your_role"] == "audience"
        assert host.receive_json()["data"]["your_role"] == "host"
        stats = client.get("/api/realtime/admin/connections", headers=keys.headers("admin")).json()
        assert stats["total"] == 3

        ev(client.app, "player.joined", {"id": "p4", "nickname": "Kim", "role": "player"}, seq=2)  # stale: ignored
        matchups = [{"matchup_id": "m0", "prompt_text": "Q0", "player_a": "p1", "player_b": "p2"},
                    {"matchup_id": "m1", "prompt_text": "Q1", "player_a": "p2", "player_b": "p3"},
                    {"matchup_id": "m2", "prompt_text": "Q2", "player_a": "p3", "player_b": "p1"}]
        ev(client.app, "prompts.assigned", {"matchups": matchups, "answer_deadline": "x"}, seq=4)
        mine = p1.receive_json()
        assert mine["type"] == "your_prompts" and [x["matchup_id"] for x in mine["data"]["prompts"]] == ["m0", "m2"]
        assert host.receive_json() == {"type": "answer_progress", "seq": None, "data": {"answered": 0, "total": 6}}
        assert aud.receive_json()["type"] == "answer_progress"     # audience gets no prompts
        p1.receive_json()

        ev(client.app, "voting.opened", {"matchup_id": "m0", "prompt_text": "Q0", "answers": {"A": "x", "B": "y"},
                                         "eligible_voters": ["p3", "aud"], "vote_deadline": "d", "index": 0, "count": 3}, seq=5)
        assert p1.receive_json()["data"]["can_vote"] is False      # author
        assert aud.receive_json()["data"]["can_vote"] is True
        host.receive_json()
        for ws in (p1, aud, host):
            assert ws.receive_json()["type"] == "vote_progress"
        ev(client.app, "vote.cast", {"matchup_id": "m0", "voter_id": "aud", "answer_slot": "A"})
        assert host.receive_json()["data"] == {"voted": 1, "eligible": 2}
        assert p1.receive_json()["type"] == "vote_progress"      # every socket sees progress
        ev(client.app, "matchup.result", {"matchup_id": "m0", "authors": {"A": "p1", "B": "p2"},
                                          "votes": {"A": 1, "B": 0}, "points": {"A": 1000, "B": 0}})
        result = p1.receive_json()
        assert result["type"] == "matchup_result" and result["data"]["nicknames"] == {"A": "Pat", "B": "Sam"}


def test_kicked_player_is_told_and_disconnected(client):
    with connect(client, "p1") as p1, connect(client, "host") as host:
        p1.receive_json()
        host.receive_json()
        ev(client.app, "player.left", {"player_id": "p1", "role": "player", "kicked": True}, seq=9)
        assert p1.receive_json()["type"] == "player_left"
        assert p1.receive_json()["type"] == "kicked"
        with pytest.raises(WebSocketDisconnect) as e:
            p1.receive_json()
        assert e.value.code == 4409
        assert host.receive_json()["data"]["player_id"] == "p1"   # everyone else just sees player_left
        stats = client.get("/api/realtime/admin/connections", headers=keys.headers("admin")).json()
        assert stats["total"] == 1


def test_host_who_also_plays_gets_prompts_on_the_phone(client, monkeypatch):
    """One signed-in account hosts on a laptop and plays on a phone (it is host_id and a player).
    The phone (view=player) must be a player and get prompts; the host screen stays the host."""
    monkeypatch.setitem(SNAPSHOT, "host_id", "p1")
    token = keys.token(sub="p1")
    with client.websocket_connect(f"/ws/rooms/{CODE}?token={token}&view=host") as screen, \
            client.websocket_connect(f"/ws/rooms/{CODE}?token={token}&view=player") as phone, \
            client.websocket_connect(f"/ws/rooms/{CODE}?token={token}") as legacy:
        assert screen.receive_json()["data"]["your_role"] == "host"
        assert phone.receive_json()["data"]["your_role"] == "player"
        assert legacy.receive_json()["data"]["your_role"] == "host"     # no view: host wins, as before
        matchups = [{"matchup_id": "m0", "prompt_text": "Q0", "player_a": "p1", "player_b": "p2"}]
        ev(client.app, "prompts.assigned", {"matchups": matchups, "answer_deadline": "x"}, seq=4)
        mine = phone.receive_json()
        assert mine["type"] == "your_prompts" and mine["data"]["prompts"][0]["matchup_id"] == "m0"
        assert screen.receive_json()["type"] == "answer_progress"      # the projector gets no prompts


def test_host_phone_without_a_seat_is_still_the_host(client):
    """A host who opens the phone view without joining keeps the host role (not rejected)."""
    with client.websocket_connect(f"/ws/rooms/{CODE}?token={keys.token(sub='host')}&view=player") as ws:
        assert ws.receive_json()["data"]["your_role"] == "host"
