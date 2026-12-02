import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import RoomSettings, Settings, SettingsPatch
from app.engine import GameEngine
from app.main import create_app
from app.store import RoomStore
from punchline_common.auth import CurrentUser
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, Topics
from punchline_common.kafka import EventProducer
from punchline_common.testing import TestKeys

PROMPTS = [{"id": f"p_{i}", "text": f"Prompt number {i}"} for i in range(40)]


class FakePrompts:
    async def get(self, path, params=None):
        exclude = set((params or {}).get("exclude", "").split(","))
        pool = [p for p in PROMPTS if p["id"] not in exclude]
        return {"prompts": pool[: int(params["count"])]}


class FakeAi:
    def __init__(self):
        self.n = 0

    async def post(self, path, json=None):
        self.n += 1
        return {"player_id": f"ai_{self.n}", "nickname": "Botty", "persona": "dad-jokes"}


def user(uid, role="player", nickname=None):
    return CurrentUser(id=uid, nickname=nickname or uid, role=role)


FAST = {"answer_seconds": 0.3, "vote_seconds": 0.3, "reveal_seconds": 0.05, "round_end_seconds": 0.05}


def make_engine(ai=None):
    producer = EventProducer("x", client_id="t", enabled=False)
    settings = Settings(kafka_enabled=False, tally_grace_seconds=0.01, result_timeout_seconds=0.2)
    return GameEngine(RoomStore(None), producer, settings, FakePrompts(), ai), producer


def events(producer, topic=Topics.GAME_EVENTS):
    return [v for t, _, v in producer.sent if t == topic]


def env(event_type, payload, code):
    return EventEnvelope.new(event_type, payload, producer="test", room_code=code)


async def wait_for(predicate, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


async def setup_game(players=4, audience=1, rounds=1, ai=None):
    engine, producer = make_engine(ai)
    host = user("host")
    room = await engine.create_room(host, RoomSettings(rounds=rounds))
    room["settings"].update(FAST)
    code = room["room_code"]
    for i in range(players):
        assert (await engine.join(code, user(f"p{i}")))["role"] == "player"
    return engine, producer, host, code


async def add_audience(engine, code, n):
    for i in range(n):
        assert (await engine.join(code, user(f"a{i}")))["role"] == "audience"   # joined mid-game


def test_join_roles_and_nicknames():
    async def run():
        engine, _, host, code = await setup_game(players=8, audience=0)
        assert (await engine.join(code, user("late")))["role"] == "audience"      # room full
        again = await engine.join(code, user("p0"))
        assert again["role"] == "player"                                         # idempotent
        dup = await engine.join(code, user("x", nickname="p1"))
        assert dup["nickname"] == "p12"                                          # nickname made unique
    asyncio.run(run())


def test_start_rules():
    async def run():
        engine, _, host, code = await setup_game(players=2, audience=0)
        with pytest.raises(ApiError) as e:
            await engine.start(code, user("p0"))
        assert e.value.code == "NOT_HOST"
        with pytest.raises(ApiError) as e:
            await engine.start(code, host)
        assert e.value.code == "NOT_ENOUGH_PLAYERS"
    asyncio.run(run())


def test_ai_fill_minimum_and_full():
    async def run():
        ai = FakeAi()
        engine, _, host, code = await setup_game(players=1, audience=0, ai=ai)
        engine.store.get(code)["settings"]["ai_fill"] = "minimum"   # FAST timers are below API minimums
        await engine.start(code, host)
        assert len(engine.store.get(code)["players"]) == 3 and ai.n == 2

        engine2, _, host2, code2 = await setup_game(players=2, audience=0, ai=FakeAi())
        engine2.store.get(code2)["settings"]["ai_fill"] = "full"
        await engine2.start(code2, host2)
        players = engine2.store.get(code2)["players"]
        assert len(players) == 8 and sum(p["is_ai"] for p in players) == 6
        assert len({p["nickname"] for p in players}) == 8
    asyncio.run(run())


def test_full_round_with_early_closes_and_tally_marker():
    async def run():
        engine, producer, host, code = await setup_game(players=4, audience=1, rounds=1)
        await engine.start(code, host)
        await add_audience(engine, code, 1)
        room = engine.store.get(code)
        assert room["phase"] == "ANSWERING"
        assigned = next(e for e in events(producer) if e["event_type"] == "prompts.assigned")
        matchups = assigned["payload"]["matchups"]
        assert len(matchups) == 4
        # every player answers exactly 2 prompts
        counts = {}
        for m in matchups:
            for pid in (m["player_a"], m["player_b"]):
                counts[pid] = counts.get(pid, 0) + 1
        assert set(counts.values()) == {2}

        for m in matchups:
            for pid in (m["player_a"], m["player_b"]):
                await engine.on_answer(env("answer.submitted",
                                           {"matchup_id": m["matchup_id"], "player_id": pid, "text": "lol"}, code))
        assert room["phase"] == "VOTING"            # closed early: all answers in

        for idx in range(4):
            m = engine.current_matchup(room)
            assert room["phase"] == "VOTING"
            assert len(m["eligible"]) == 3          # 2 other players + 1 audience
            for voter in m["eligible"]:
                await engine.on_vote(env("vote.cast", {"matchup_id": m["matchup_id"], "voter_id": voter,
                                                        "answer_slot": "A"}, code))
            assert room["phase"] == "TALLYING"      # closed early: all votes in
            await wait_for(lambda: any(v["payload"]["matchup_id"] == m["matchup_id"]
                                       for v in events(producer, Topics.VOTES_CAST)))
            marker = events(producer, Topics.VOTES_CAST)[-1]
            assert marker["event_type"] == "tally.requested" and marker["payload"]["status"] == "scored"
            await engine.on_result(env("matchup.result", {
                "matchup_id": m["matchup_id"], "votes": {"A": 3, "B": 0},
                "authors": {"A": m["player_a"], "B": m["player_b"]},
                "points": {"A": 1250, "B": 0}, "sweep": True}, code))
            assert room["phase"] == "MATCHUP_RESULT"
            await wait_for(lambda: room["phase"] != "MATCHUP_RESULT")

        await wait_for(lambda: room["phase"] == "GAME_OVER")
        over = next(e for e in events(producer) if e["event_type"] == "game.over")
        assert sum(s["score"] for s in over["payload"]["standings"]) == 4 * 1250
        assert all(s["score"] == 1250 for s in over["payload"]["standings"])   # each player is author A exactly once
        assert over["payload"]["standings"][0]["rank"] == 1 and over["payload"]["standings"][3]["rank"] == 1
        seqs = [e["room_seq"] for e in events(producer)]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    asyncio.run(run())


def test_timers_forfeit_void_and_missing_result():
    async def run():
        engine, producer, host, code = await setup_game(players=3, audience=0, rounds=1)
        await engine.start(code, host)
        room = engine.store.get(code)
        m0 = room["game"]["matchups"][0]
        # only player A of matchup 0 answers; the rest time out
        await engine.on_answer(env("answer.submitted", {"matchup_id": m0["matchup_id"],
                                                         "player_id": m0["player_a"], "text": "hi"}, code))
        await wait_for(lambda: room["phase"] != "ANSWERING")
        statuses = [m["status"] for m in room["game"]["matchups"]]
        assert statuses == ["forfeit", "void", "void"]
        marker = events(producer, Topics.VOTES_CAST)[0]["payload"]
        assert marker["status"] == "forfeit" and marker["answered_slot"] == "A"
        # scoring never answers: the result timeout moves the game on
        await wait_for(lambda: room["phase"] == "GAME_OVER", timeout=5)
    asyncio.run(run())


def test_restart_resumes_timers():
    async def run():
        engine, producer, host, code = await setup_game(players=3, audience=0)
        await engine.start(code, host)
        room = engine.store.get(code)
        # simulate a crash: drop the running timer task, then build a new engine on the same store
        for task in list(engine._tasks.values()):
            task.cancel()
        engine2 = GameEngine(engine.store, producer, engine.settings, FakePrompts())
        assert await engine2.resume_timers() == 1
        await wait_for(lambda: room["phase"] != "ANSWERING")
    asyncio.run(run())


keys = TestKeys()


def test_http_api():
    app = create_app(Settings(kafka_enabled=False), prompts=FakePrompts(), verifier=keys.verifier(), use_mongo=False)
    with TestClient(app) as client:
        host = keys.headers(sub="host", nickname="Host")
        r = client.post("/api/rooms", json={"rounds": 2, "ai_fill": "minimum"}, headers=host)
        assert r.status_code == 201, r.text
        code = r.json()["room_code"]
        for i in range(3):
            assert client.post(f"/api/rooms/{code}/join", headers=keys.headers(sub=f"p{i}")).json()["role"] == "player"
        assert client.post(f"/api/rooms/{code}/start", headers=keys.headers(sub="p0")).status_code == 403
        assert client.post(f"/api/rooms/{code}/start", headers=host).status_code == 200
        snap = client.get(f"/api/rooms/{code}", headers=keys.headers()).json()
        assert snap["phase"] == "ANSWERING" and snap["round"] == 1
        mine = client.get(f"/api/rooms/{code}/my-prompts", headers=keys.headers(sub="p1")).json()["prompts"]
        assert len(mine) == 2
        assert client.get(f"/internal/rooms/{code}/snapshot", headers=keys.headers()).status_code == 403
        internal = client.get(f"/internal/rooms/{code}/snapshot", headers=keys.headers("service")).json()
        assert len(internal["matchups"]) == 3
        assert client.get("/api/rooms/ZZZZ", headers=keys.headers()).status_code == 404
        assert client.get("/api/rooms/admin/active", headers=keys.headers("admin")).json()["rooms"][0]["room_code"] == code


def test_idle_lobby_closes_and_activity_postpones_it():
    async def run():
        producer = EventProducer("x", client_id="t", enabled=False)
        settings = Settings(kafka_enabled=False, lobby_idle_minutes=0.3 / 60)   # 0.3 s
        engine = GameEngine(RoomStore(None), producer, settings, FakePrompts())
        room = await engine.create_room(user("host"), RoomSettings())
        code = room["room_code"]
        assert room["deadline"] is None                       # housekeeping timer is not a countdown
        await asyncio.sleep(0.2)
        await engine.join(code, user("p0"))                   # activity restarts the 0.3 s idle timer
        await asyncio.sleep(0.2)
        assert engine.store.get(code) is not None
        await wait_for(lambda: engine.store.get(code) is None)
        assert room["phase"] == "CLOSED" and room["active"] is False
        closed = [e for e in events(producer) if e["event_type"] == "room.closed"]
        assert len(closed) == 1 and closed[0]["payload"]["reason"] == "expired"
    asyncio.run(run())


def test_started_game_is_not_closed_by_lobby_timer():
    async def run():
        producer = EventProducer("x", client_id="t", enabled=False)
        settings = Settings(kafka_enabled=False, lobby_idle_minutes=0.2 / 60)
        engine = GameEngine(RoomStore(None), producer, settings, FakePrompts())
        room = await engine.create_room(user("host"), RoomSettings())
        for i in range(3):
            await engine.join(room["room_code"], user(f"p{i}"))
        await engine.start(room["room_code"], user("host"))
        await asyncio.sleep(0.4)
        assert room["phase"] == "ANSWERING" and engine.store.get(room["room_code"]) is not None
    asyncio.run(run())


def test_host_can_close_only_between_games():
    async def run():
        engine, producer, host, code = await setup_game(players=3, audience=0)
        with pytest.raises(ApiError) as e:
            await engine.close(code, user("p0"))
        assert e.value.code == "NOT_HOST"
        await engine.start(code, host)
        with pytest.raises(ApiError) as e:
            await engine.close(code, host)
        assert e.value.code == "GAME_IN_PROGRESS"

        engine2, producer2, host2, code2 = await setup_game(players=1, audience=0)
        await engine2.close(code2, host2)
        assert engine2.store.get(code2) is None
        with pytest.raises(ApiError) as e:
            await engine2.join(code2, user("late"))
        assert e.value.code == "ROOM_NOT_FOUND"
    asyncio.run(run())


def test_rooms_without_expiry_get_one_at_startup():
    async def run():
        engine, producer, host, code = await setup_game(players=1, audience=0)
        room = engine.store.get(code)
        await engine.cancel_phase_timer(room)            # simulate a room saved before idle timeouts
        assert await engine.expire_orphans() == 1
        assert room["timer_id"] and await engine.expire_orphans() == 0
    asyncio.run(run())


def test_finished_game_keeps_prompts_answers_and_scores():
    async def run():
        engine, producer, host, code = await setup_game(players=3, audience=0, rounds=1)
        await engine.start(code, host)
        room = engine.store.get(code)
        for m in room["game"]["matchups"]:
            for pid in (m["player_a"], m["player_b"]):
                await engine.on_answer(env("answer.submitted", {"matchup_id": m["matchup_id"], "player_id": pid,
                                                                 "text": f"{pid} answer"}, code))
        for _ in range(3):
            m = engine.current_matchup(room)
            await wait_for(lambda: room["phase"] == "VOTING")
            await engine.on_vote(env("vote.cast", {"matchup_id": m["matchup_id"], "voter_id": m["eligible"][0],
                                                    "answer_slot": "B"}, code))
            await wait_for(lambda: room["phase"] == "TALLYING")
            await engine.on_result(env("matchup.result", {
                "matchup_id": m["matchup_id"], "votes": {"A": 0, "B": 1}, "status": "scored", "sweep": False,
                "authors": {"A": m["player_a"], "B": m["player_b"]}, "points": {"A": 0, "B": 1000}}, code))
        await wait_for(lambda: room["phase"] == "GAME_OVER")
        game_id = room["game"]["game_id"]

        mine = await engine.store.games_for_player("p0", 10)
        assert [g["game_id"] for g in mine] == [game_id] and "matchups" not in mine[0]
        assert await engine.store.games_for_player("stranger", 10) == []
        full = await engine.store.get_game(game_id)
        assert len(full["matchups"]) == 3
        first = full["matchups"][0]
        assert first["prompt_text"].startswith("Prompt number") and first["answers"]["A"].endswith("answer")
        assert first["points"] == {"A": 0, "B": 1000} and first["nicknames"]["A"] in {"p0", "p1", "p2"}
        over = next(e for e in events(producer) if e["event_type"] == "game.over")
        assert "matchups" not in over["payload"]           # the Kafka event stays small
    asyncio.run(run())


def test_history_endpoints_are_limited_to_players():
    app = create_app(Settings(kafka_enabled=False), prompts=FakePrompts(), verifier=keys.verifier(), use_mongo=False)
    with TestClient(app) as client:
        store = client.app.state.engine.store
        store.games_mem.append({"game_id": "g_x", "ended_at": "2026-12-01T00:00:00Z", "room_code": "QKZT",
                                "players": [{"id": "u_sam", "nickname": "sam"}], "standings": [], "matchups": []})
        mine = client.get("/api/rooms/history/me", headers=keys.headers(sub="u_sam")).json()["games"]
        assert [g["game_id"] for g in mine] == ["g_x"]
        assert client.get("/api/rooms/history/g_x", headers=keys.headers(sub="u_sam")).status_code == 200
        assert client.get("/api/rooms/history/g_x", headers=keys.headers(sub="u_other")).status_code == 403
        assert client.get("/api/rooms/history/g_x", headers=keys.headers("admin")).status_code == 200
        assert client.get("/api/rooms/history/nope", headers=keys.headers(sub="u_sam")).status_code == 404
        assert client.get("/api/rooms/history/me").status_code == 401


def test_kicked_player_cannot_rejoin_in_lobby_or_mid_game():
    async def run():
        engine, producer, host, code = await setup_game(players=4, audience=0)
        await engine.kick(code, host, "p3")                       # in the lobby
        with pytest.raises(ApiError) as e:
            await engine.join(code, user("p3"))
        assert e.value.code == "KICKED"
        await engine.start(code, host)
        await engine.kick(code, host, "p2")                       # mid-game: stays listed as left
        with pytest.raises(ApiError) as e:
            await engine.join(code, user("p2"))
        assert e.value.code == "KICKED"
        room = engine.store.get(code)
        assert next(p for p in room["players"] if p["id"] == "p2")["left"] is True
        left = [e for e in events(producer) if e["event_type"] == "player.left"]
        assert [x["payload"]["kicked"] for x in left] == [True, True]
        assert (await engine.join(code, user("p0")))["role"] == "player"   # others are unaffected
    asyncio.run(run())
