import asyncio

from fastapi.testclient import TestClient

from app.main import Settings, build_consumers, create_app, ranked
from punchline_common.events import EventEnvelope
from punchline_common.testing import TestKeys

keys = TestKeys()


class FakeRepo:
    def __init__(self):
        self.scores, self.totals, self.done = {}, {}, set()

    async def set_game_score(self, game_id, room_code, player_id, nickname, total):
        self.scores[(game_id, player_id)] = {"game_id": game_id, "player_id": player_id,
                                             "nickname": nickname, "total": total}

    async def record_game(self, game):
        if game["game_id"] in self.done:
            return False
        self.done.add(game["game_id"])
        for row in game["standings"]:
            t = self.totals.setdefault(row["player_id"], {"_id": row["player_id"], "games_played": 0,
                                                          "wins": 0, "total_points": 0})
            t.update(nickname=row["nickname"], is_ai=row.get("is_ai", False))
            t["games_played"] += 1
            t["wins"] += row["player_id"] in game["winner_ids"]
            t["total_points"] += row["score"]
        return True

    async def game(self, game_id):
        return sorted([dict(v) for (g, _), v in self.scores.items() if g == game_id], key=lambda r: -r["total"])

    async def alltime(self, limit, include_ai, registered_only=False):
        rows = [v for v in self.totals.values() if (include_ai or not v.get("is_ai"))
                and (not registered_only or v["_id"].startswith("u_"))]
        return sorted(rows, key=lambda r: -r["total_points"])[:limit]

    async def player(self, pid):
        doc = self.totals.get(pid)
        if not doc:
            return None, 0
        return doc, 1 + sum(1 for v in self.totals.values() if v["total_points"] > doc["total_points"])


def test_ranked_ties_share_place():
    rows = ranked([{"s": 9}, {"s": 5}, {"s": 5}, {"s": 1}], "s")
    assert [r["rank"] for r in rows] == [1, 2, 2, 4]


def test_events_and_api():
    repo = FakeRepo()
    with TestClient(create_app(Settings(kafka_enabled=False), verifier=keys.verifier(), repo=repo)) as c:
        consumer = build_consumers(c.app)[0]

        def send(t, payload):
            asyncio.run(consumer.dispatch(EventEnvelope.new(t, payload, producer="x", room_code="QKZT").to_json()))

        send("score.updated", {"game_id": "g_1", "player_id": "p1", "nickname": "Pat", "delta": 500, "total": 500})
        send("score.updated", {"game_id": "g_1", "player_id": "p1", "nickname": "Pat", "delta": 500, "total": 1000})
        send("score.updated", {"game_id": "g_1", "player_id": "p1", "nickname": "Pat", "delta": 500, "total": 1000})  # redelivery
        send("score.updated", {"game_id": "g_1", "player_id": "p2", "nickname": "Sam", "delta": 300, "total": 300})
        board = c.get("/api/leaderboard/games/g_1", headers=keys.headers()).json()["players"]
        assert [(r["player_id"], r["total"], r["rank"]) for r in board] == [("p1", 1000, 1), ("p2", 300, 2)]

        over = {"game_id": "g_1", "winner_ids": ["p1"], "standings": [
            {"player_id": "p1", "nickname": "Pat", "score": 1000},
            {"player_id": "p2", "nickname": "Sam", "score": 300},
            {"player_id": "ai_1", "nickname": "Bot", "score": 2000, "is_ai": True}]}
        send("game.over", over)
        send("game.over", over)   # redelivery: counted once
        top = c.get("/api/leaderboard/alltime").json()["players"]
        assert [r["player_id"] for r in top] == ["p1", "p2"] and top[0]["wins"] == 1 and top[0]["games_played"] == 1
        with_ai = c.get("/api/leaderboard/alltime?include_ai=true").json()["players"]
        assert with_ai[0]["player_id"] == "ai_1"
        me = c.get("/api/leaderboard/players/p2", headers=keys.headers()).json()
        assert me["rank"] == 3
        assert c.get("/api/leaderboard/players/nobody", headers=keys.headers()).status_code == 404


def test_registered_only_hides_guests():
    import asyncio
    repo = FakeRepo()
    asyncio.run(repo.record_game({"game_id": "g_9", "winner_ids": ["g_guest"], "standings": [
        {"player_id": "g_guest", "nickname": "Guest", "score": 5000},
        {"player_id": "u_sam", "nickname": "sam", "score": 1000}]}))
    with TestClient(create_app(Settings(kafka_enabled=False), verifier=keys.verifier(), repo=repo)) as c:
        everyone = c.get("/api/leaderboard/alltime").json()["players"]
        accounts = c.get("/api/leaderboard/alltime?registered_only=true").json()["players"]
    assert [r["player_id"] for r in everyone] == ["g_guest", "u_sam"]
    assert [(r["player_id"], r["total_points"], r["games_played"], r["rank"]) for r in accounts] == [("u_sam", 1000, 1, 1)]
