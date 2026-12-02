"""End to end: bots play a full 3-round game with an audience through the gateway, and
every score, leaderboard and usage statistic is checked against the expected math.

Needs the docker compose stack (with an admin account `admin` / `localpass123`):
  .venv/Scripts/python -m pytest tests/e2e/test_full_game.py -v
"""

import asyncio
import random

import httpx
import pytest

from bots import BASE, Bot, Watcher, answer_all, expected_points

FAST = {"rounds": 3, "answer_seconds": 20, "vote_seconds": 10, "reveal_seconds": 1, "round_end_seconds": 1}
ADMIN = {"username": "admin", "password": "localpass123"}


async def play_game():
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
        host = await Bot(client, "Host").login()
        players = [await Bot(client, n).login() for n in ("Ann", "Ben", "Cat", "Dan")]
        audience = [await Bot(client, n).login() for n in ("Viv", "Wes")]
        everyone = players + audience

        r = await host.post("/api/rooms", FAST)
        assert r.status_code == 201, r.text
        code = r.json()["room_code"]

        # access control: only the host may start, and only with 3+ players
        await players[0].post(f"/api/rooms/{code}/join")
        assert (await players[0].post(f"/api/rooms/{code}/start")).status_code == 403
        assert (await host.post(f"/api/rooms/{code}/start")).json()["error"]["code"] == "NOT_ENOUGH_PLAYERS"
        for p in players[1:]:
            assert (await p.post(f"/api/rooms/{code}/join")).json()["role"] == "player"

        watch = await Watcher(host, code).start()
        phone = await Watcher(players[0], code).start()
        r = await host.post(f"/api/rooms/{code}/start")
        assert r.status_code == 200, r.text
        game_id = r.json()["game_id"]
        for a in audience:   # joining after the start makes them audience
            assert (await a.post(f"/api/rooms/{code}/join")).json()["role"] == "audience"
        await Watcher(audience[0], code).start()

        _, mine = await phone.wait_for("your_prompts")
        assert len(mine["data"]["prompts"]) == 2          # every player answers exactly 2 prompts

        checked = 0
        position = 0
        for round_no in (1, 2, 3):
            position, started = await watch.wait_for("round_started", position)
            multiplier = started["data"]["multiplier"]
            assert multiplier == (2 if round_no == 3 else 1)
            await asyncio.sleep(0.3)
            await answer_all(players, code)
            for _ in range(len(players)):                   # one matchup per player each round
                position, opened = await watch.wait_for("voting_opened", position)
                mid = opened["data"]["matchup_id"]
                cast = {"A": 0, "B": 0}
                statuses = {}
                retries = []
                for bot in everyone:
                    slot = random.choice("AB")
                    r = await bot.post("/api/input/votes", {"room_code": code, "matchup_id": mid, "answer_slot": slot})
                    statuses[bot.nickname] = r.status_code
                    if r.status_code == 202:
                        cast[slot] += 1
                        again = await bot.post("/api/input/votes", {"room_code": code, "matchup_id": mid, "answer_slot": slot})
                        retries.append(again.status_code)
                assert sorted(statuses.values()) == [202] * 4 + [403] * 2, statuses   # 2 authors refused
                # no double votes: 409, except the last voter, whose vote may already have closed voting early
                assert retries[:-1] == [409] * 3 and retries[-1] in (409, 410), retries
                position, result = await watch.wait_for("matchup_result", position,
                                                        where=lambda d, mid=mid: d["matchup_id"] == mid)
                assert result["data"]["votes"] == cast
                assert result["data"]["points"] == expected_points(cast, multiplier)
                checked += 1
        position, over = await watch.wait_for("game_over", position)
        standings = {s["player_id"]: s["score"] for s in over["data"]["standings"]}

        # scoring-service's stored results add up to the final standings
        results = (await host.get(f"/api/scoring/games/{game_id}/matchups")).json()["matchups"]
        assert len(results) == checked == 12
        totals = {p.id: 0 for p in players}
        for m in results:
            for slot in "AB":
                totals[m["authors"][slot]] += m["points"][slot]
        assert totals == standings

        # leaderboard-service agrees (it is fed by Kafka, so allow a moment)
        for _ in range(20):
            board = (await host.get(f"/api/leaderboard/games/{game_id}")).json()["players"]
            if {b["player_id"]: b["total"] for b in board} == standings:
                break
            await asyncio.sleep(0.5)
        assert {b["player_id"]: b["total"] for b in board} == standings
        return client, code, game_id, players


async def check_stats():
    async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
        player = await Bot(client, "Nosy").login()
        assert (await player.get("/api/stats/endpoints")).status_code == 403        # admin only
        login = await client.post("/api/auth/login", json=ADMIN)
        assert login.status_code == 200, "create the admin first: docker compose exec auth-service python -m app.cli create-admin admin localpass123"
        admin = {"Authorization": f"Bearer {login.json()['access_token']}"}
        rows = []
        for _ in range(30):     # stats consumes metrics.requests asynchronously
            rows = (await client.get("/api/stats/endpoints?window=15m", headers=admin)).json()["rows"]
            routes = {(r["service"], r["route"]) for r in rows}
            if ("input-service", "/api/input/votes") in routes and ("realtime-service", "/ws/rooms/{code}") in routes:
                break
            await asyncio.sleep(1)
        routes = {(r["service"], r["route"]) for r in rows}
        for expected in [("auth-service", "/api/auth/guest"), ("room-service", "/api/rooms/{code}/join"),
                         ("room-service", "/api/rooms/{code}/start"), ("input-service", "/api/input/answers"),
                         ("input-service", "/api/input/votes"), ("scoring-service", "/api/scoring/games/{game_id}/matchups"),
                         ("leaderboard-service", "/api/leaderboard/games/{game_id}"), ("realtime-service", "/ws/rooms/{code}"),
                         ("prompt-service", "/internal/prompts/random")]:
            assert expected in routes, f"{expected} missing from usage stats"
        votes = next(r for r in rows if r["route"] == "/api/input/votes")
        assert votes["errors_4xx"] > 0 and votes["p95_ms"] is not None
        live = (await client.get("/api/stats/live", headers=admin)).json()
        assert live["active_rooms"] >= 1
        services = (await client.get("/api/stats/services", headers=admin)).json()["services"]
        assert all(s["up"] for s in services if s["up"] is not None)

        # the dashboard: login page, admin login, then the Dash app
        dash = httpx.Client(base_url=BASE, follow_redirects=False)
        assert dash.get("/admin/").status_code == 302
        r = dash.post("/admin/login", data=ADMIN)
        assert r.status_code == 302 and r.headers["location"] == "/admin/"
        assert "Punchline Admin" in dash.get("/admin/").text


def test_full_game_scores_and_stats():
    asyncio.run(play_game())
    asyncio.run(check_stats())
