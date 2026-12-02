"""Resilience against the real docker compose stack (it restarts containers):

1. room-service restarts mid-game: its MongoDB timers resume and the game finishes.
2. a fresh input-service starts mid-game: it replays Kafka and accepts answers for the running room.
3. scoring-service is killed mid-vote: on restart it re-reads the uncommitted votes, so none are lost.

  .venv/Scripts/python -m pytest tests/e2e/test_resilience.py -v
"""

import asyncio
import time

import httpx

from bots import BASE, Bot, answer_all, compose, wait_ready


async def phase_of(bot: Bot, code: str) -> dict:
    r = await bot.get(f"/api/rooms/{code}")
    return r.json() if r.status_code == 200 else {"phase": f"HTTP {r.status_code}"}


async def wait_phase(bot: Bot, code: str, phases: set[str], timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    snap = {}
    while time.monotonic() < deadline:
        try:
            snap = await phase_of(bot, code)
            if snap.get("phase") in phases:
                return snap
        except httpx.HTTPError:
            pass
        await asyncio.sleep(0.5)
    raise TimeoutError(f"room {code} never reached {phases}; last phase {snap.get('phase')}")


async def new_game(client, settings: dict, n_players: int = 3):
    host = await Bot(client, "Host").login()
    players = [await Bot(client, f"P{i}").login() for i in range(n_players)]
    code = (await host.post("/api/rooms", settings)).json()["room_code"]
    for p in players:
        await p.post(f"/api/rooms/{code}/join")
    r = await host.post(f"/api/rooms/{code}/start")
    assert r.status_code == 200, r.text
    return host, players, code


async def skip_to_end(host: Bot, code: str, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (await phase_of(host, code))["phase"] == "GAME_OVER":
            return
        await host.post(f"/api/rooms/{code}/skip")
        await asyncio.sleep(0.4)
    raise TimeoutError("game did not finish")


def test_room_service_restart_resumes_timers():
    async def run():
        async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
            host, players, code = await new_game(client, {"rounds": 1, "answer_seconds": 15})
            assert (await phase_of(host, code))["phase"] == "ANSWERING"
            compose("restart", "room-service")
            await wait_ready(8002)
            # nobody answers: only the resumed timer can end ANSWERING
            snap = await wait_phase(host, code, {"VOTING", "TALLYING", "MATCHUP_RESULT", "ROUND_END", "GAME_OVER"}, 40)
            assert snap["round"] == 1
            await skip_to_end(host, code)
    asyncio.run(run())


def test_fresh_input_service_replays_running_rooms():
    async def run():
        async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
            host, players, code = await new_game(client, {"rounds": 1, "answer_seconds": 60})
            compose("restart", "input-service")       # new process, empty memory
            await wait_ready(8004)                     # ready only after the Kafka replay
            assert await answer_all(players, code) == 6
            await wait_phase(host, code, {"VOTING"}, 15)   # every answer counted: closed early
            await skip_to_end(host, code)
    asyncio.run(run())


def test_scoring_killed_mid_vote_loses_no_votes():
    async def run():
        async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
            host, players, code = await new_game(client, {"rounds": 1, "answer_seconds": 30, "vote_seconds": 12},
                                                 n_players=5)
            await answer_all(players, code)
            snap = await wait_phase(host, code, {"VOTING"}, 20)
            mid = snap["current_matchup"]["matchup_id"]
            cast = 0
            for p in players:
                r = await p.post("/api/input/votes", {"room_code": code, "matchup_id": mid, "answer_slot": "A"})
                if r.status_code == 202:
                    cast += 1
                if cast == 2:
                    break                             # 3 eligible voters: voting stays open
            await asyncio.sleep(1.5)                  # let scoring buffer the votes and commit
            compose("kill", "scoring-service")        # no graceful shutdown
            await wait_phase(host, code, {"TALLYING"}, 20)    # voting ended; tally marker sent while scoring is down
            compose("start", "scoring-service")
            await wait_ready(8005)
            snap = await wait_phase(host, code, {"MATCHUP_RESULT", "VOTING", "ROUND_END", "GAME_OVER"}, 30)
            stored = (await host.get(f"/api/scoring/matchups/{mid}")).json()
            assert stored["votes"] == {"A": 2, "B": 0}, stored     # both votes survived the crash
            await skip_to_end(host, code)
    asyncio.run(run())
