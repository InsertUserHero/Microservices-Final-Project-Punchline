"""End to end: AI players from ai-player-service fill a room and play a full game.

Needs the docker compose stack, including ai-player-service. With LLM_API_KEY set the bots'
answers come from the LLM; without it they use canned answers. Either way the game must finish.
  .venv/Scripts/python -m pytest tests/e2e/test_ai_players.py -v
"""

import asyncio
import random

import httpx

from bots import BASE, Bot, Watcher, answer_all

# The bots pause 3-12 s before answering, so the answer timer must leave room for that.
SETTINGS = {"rounds": 1, "answer_seconds": 30, "vote_seconds": 12, "reveal_seconds": 1, "round_end_seconds": 1}


async def play_with_ai():
    async with httpx.AsyncClient(base_url=BASE, timeout=15) as client:
        host = await Bot(client, "Host").login()
        human = await Bot(client, "Hugo").login()

        r = await host.post("/api/rooms", {**SETTINGS, "ai_fill": "minimum"})
        assert r.status_code == 201, r.text
        code = r.json()["room_code"]
        assert (await human.post(f"/api/rooms/{code}/join")).json()["role"] == "player"

        watch = await Watcher(host, code).start()
        r = await host.post(f"/api/rooms/{code}/start")      # tops up to 3 players with AI
        assert r.status_code == 200, r.text
        game_id = r.json()["game_id"]

        position, started = await watch.wait_for("game_started")
        players = started["data"]["players"]
        assert len(players) == 3 and sum(p["is_ai"] for p in players) == 2, players

        await asyncio.sleep(0.3)
        await answer_all([human], code)
        for _ in range(3):                                     # 3 players -> 3 matchups
            position, opened = await watch.wait_for("voting_opened", position, timeout=45)
            # The host's socket does not say who may vote; the human tries, and gets 403 on their own matchup.
            r = await human.post("/api/input/votes", {"room_code": code, "matchup_id": opened["data"]["matchup_id"],
                                                      "answer_slot": random.choice("AB")})
            assert r.status_code in (202, 403), r.text
            position, _ = await watch.wait_for("matchup_result", position, timeout=30)
        position, over = await watch.wait_for("game_over", position, timeout=30)

        # every matchup was scored: both answers present, so the AI players answered theirs
        results = (await host.get(f"/api/scoring/games/{game_id}/matchups")).json()["matchups"]
        assert len(results) == 3 and all(m["status"] == "scored" for m in results), results

        # the AI answers are real text within the limit
        history = (await human.get(f"/api/rooms/history/{game_id}")).json()
        ai_ids = {p["id"] for p in players if p["is_ai"]}
        ai_answers = [m["answers"][slot] for m in history["matchups"] for slot in "AB"
                      if m["authors"][slot] in ai_ids]
        assert len(ai_answers) == 4 and all(a and len(a) <= 80 for a in ai_answers), ai_answers

        await host.post(f"/api/rooms/{code}/close")
        await watch.close()
        return ai_answers


async def fill_full_room():
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        host = await Bot(client, "Host").login()
        human = await Bot(client, "Fay").login()
        code = (await host.post("/api/rooms", {**SETTINGS, "ai_fill": "full"})).json()["room_code"]
        await human.post(f"/api/rooms/{code}/join")
        watch = await Watcher(host, code).start()
        assert (await host.post(f"/api/rooms/{code}/start")).status_code == 200
        _, started = await watch.wait_for("game_started")
        players = started["data"]["players"]
        assert len(players) == 8 and sum(p["is_ai"] for p in players) == 7
        assert len({p["nickname"] for p in players}) == 8
        # A room cannot be closed mid-game; this one-round game plays itself out.
        await watch.close()


def test_ai_players_finish_a_game():
    answers = asyncio.run(play_with_ai())
    print("AI answers:", answers)


def test_ai_fill_full_seats_eight():
    asyncio.run(fill_full_room())
