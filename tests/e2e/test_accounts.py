"""Accounts end to end: registered players (plus one guest) play a game; afterwards each
account sees the game in its history with every prompt and answer, strangers cannot,
and the accounts-only leaderboard lists the accounts but not the guest.

  .venv/Scripts/python -m pytest tests/e2e/test_accounts.py -v
"""

import asyncio
import secrets

import httpx

from bots import BASE, Bot, Watcher, answer_all


class Account(Bot):
    async def register(self) -> "Account":
        r = await self.client.post("/api/auth/register", json={"username": self.nickname, "password": "password123"})
        assert r.status_code == 201, r.text
        self.token, self.id = r.json()["access_token"], r.json()["user"]["id"]
        return self


def test_accounts_history_and_leaderboard():
    async def run():
        tag = secrets.token_hex(3)
        async with httpx.AsyncClient(base_url=BASE, timeout=10) as client:
            host = await Bot(client, "Host").login()
            accounts = [await Account(client, f"{n}_{tag}").register() for n in ("ann", "ben", "cat")]
            guest = await Bot(client, f"Guest{tag}").login()
            outsider = await Account(client, f"out_{tag}").register()

            code = (await host.post("/api/rooms", {"rounds": 1, "answer_seconds": 20, "vote_seconds": 8,
                                                   "reveal_seconds": 1, "round_end_seconds": 1})).json()["room_code"]
            for p in accounts + [guest]:
                assert (await p.post(f"/api/rooms/{code}/join")).json()["role"] == "player"
            watch = await Watcher(host, code).start()
            game_id = (await host.post(f"/api/rooms/{code}/start")).json()["game_id"]
            await asyncio.sleep(0.3)
            await answer_all(accounts + [guest], code)
            position = 0
            for _ in range(4):
                position, opened = await watch.wait_for("voting_opened", position)
                mid = opened["data"]["matchup_id"]
                for voter in accounts + [guest]:
                    await voter.post("/api/input/votes", {"room_code": code, "matchup_id": mid, "answer_slot": "A"})
                position, _ = await watch.wait_for("matchup_result", position,
                                                   where=lambda d, mid=mid: d["matchup_id"] == mid)
            await watch.wait_for("game_over", position)

            # history: summary list, then full details with prompts and answers
            games = (await accounts[0].get("/api/rooms/history/me")).json()["games"]
            assert games[0]["game_id"] == game_id and "matchups" not in games[0]
            detail = (await accounts[0].get(f"/api/rooms/history/{game_id}")).json()
            assert len(detail["matchups"]) == 4
            for m in detail["matchups"]:
                assert m["prompt_text"] and m["answers"]["A"] and m["answers"]["B"]
                assert m["votes"]["A"] == 2 and m["points"]["A"] > m["points"]["B"]   # everyone voted A
            assert (await outsider.get(f"/api/rooms/history/{game_id}")).status_code == 403
            assert (await outsider.get("/api/rooms/history/me")).json()["games"] == []

            # accounts-only leaderboard (fed by Kafka: allow a moment)
            names = {a.id for a in accounts}
            for _ in range(20):
                board = (await client.get("/api/leaderboard/alltime?registered_only=true&limit=100")).json()["players"]
                rows = {r["player_id"]: r for r in board}
                if names <= rows.keys():
                    break
                await asyncio.sleep(0.5)
            assert names <= rows.keys()
            assert guest.id not in rows and all(r["player_id"].startswith("u_") for r in board)
            for a in accounts:
                assert rows[a.id]["games_played"] == 1 and rows[a.id]["nickname"] == a.nickname
            totals = {s["player_id"]: s["score"] for s in detail["standings"]}
            assert all(rows[a.id]["total_points"] == totals[a.id] for a in accounts)
    asyncio.run(run())
