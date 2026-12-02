import asyncio

import pytest
from fastapi.testclient import TestClient

from app.main import MatchupRepository, Settings, create_app
from app.scoring import Tallier, calculate
from punchline_common.events import EventEnvelope, TallyRequested, Topics
from punchline_common.kafka import EventProducer
from punchline_common.testing import TestKeys


def marker(status="scored", mult=1, mid="g_1-r1-m0", answered=None):
    return TallyRequested(matchup_id=mid, game_id="g_1", round=1, multiplier=mult, prompt_id="p_1",
                          authors={"A": "p1", "B": "p2"}, nicknames={"A": "Pat", "B": "Sam"},
                          status=status, answered_slot=answered)


@pytest.mark.parametrize("votes,mult,expected,sweep", [
    ({"a": "A", "b": "A", "c": "B"}, 1, {"A": 670, "B": 330}, False),     # 666.7 -> 670, 333.3 -> 330
    ({"a": "A", "b": "A"}, 1, {"A": 1250, "B": 0}, True),                   # sweep bonus
    ({"a": "B", "b": "B", "c": "B"}, 2, {"A": 0, "B": 2500}, True),         # round 3 doubles pool and bonus
    ({"a": "A"}, 1, {"A": 1000, "B": 0}, False),                            # one voter: no sweep
    ({"a": "A", "b": "B"}, 1, {"A": 500, "B": 500}, False),                 # tie
    ({}, 1, {"A": 0, "B": 0}, False),                                       # no votes
])
def test_calculate(votes, mult, expected, sweep):
    r = calculate(marker(mult=mult), votes)
    assert r.points == expected and r.sweep is sweep
    assert r.winner_id == (None if expected["A"] == expected["B"] else ("p1" if expected["A"] > expected["B"] else "p2"))


def test_forfeit_and_void():
    assert calculate(marker("forfeit", answered="B"), {}).points == {"A": 0, "B": 1000}
    assert calculate(marker("void"), {"x": "A"}).points == {"A": 0, "B": 0}


class FakeConsumer:
    current = None


def vote(mid, voter, slot):
    return EventEnvelope.new("vote.cast", {"matchup_id": mid, "voter_id": voter, "answer_slot": slot},
                             producer="input", room_code="QKZT")


def tally_event(m):
    return EventEnvelope.new("tally.requested", m, producer="room", room_code="QKZT", game_id="g_1")


def test_tally_flow_offsets_and_restart():
    async def run():
        repo = MatchupRepository(None)
        producer = EventProducer("x", client_id="t", enabled=False)
        t = Tallier(repo, producer)
        t.consumer = FakeConsumer()
        tp = (Topics.VOTES_CAST, 3)

        def at(offset):
            t.consumer.current = (tp[0], tp[1], offset)

        at(10); await t.on_vote(vote("g_1-r1-m0", "v1", "A"))
        at(11); await t.on_vote(vote("g_1-r1-m1", "v1", "B"))        # a second matchup opens
        at(12); await t.on_vote(vote("g_1-r1-m0", "v1", "B"))        # duplicate voter: first vote kept
        at(13); await t.on_vote(vote("g_1-r1-m0", "v2", "A"))
        assert t.commit_offsets() == {tp: 10}                           # never past an open matchup's first vote

        at(14); await t.on_tally(tally_event(marker(mid="g_1-r1-m0")))
        assert t.commit_offsets() == {tp: 11}
        sent = [(topic, v) for topic, _, v in producer.sent]
        result = next(v for topic, v in sent if topic == Topics.MATCHUP_RESULTS)["payload"]
        assert result["votes"] == {"A": 2, "B": 0} and result["sweep"] and result["points"]["A"] == 1250
        scores = [v["payload"] for topic, v in sent if topic == Topics.SCORES_UPDATED]
        assert {s["player_id"]: s["total"] for s in scores} == {"p1": 1250, "p2": 0}

        at(15); await t.on_vote(vote("g_1-r1-m0", "late", "B"))        # after the tally: ignored
        at(16); await t.on_tally(tally_event(marker(mid="g_1-r1-m1")))
        assert t.commit_offsets() == {tp: 17}

        # restart: a new Tallier rebuilds totals and processed matchups from MongoDB
        t2 = Tallier(repo, producer)
        t2.consumer = FakeConsumer()
        t2.consumer.current = (tp[0], tp[1], 14)
        before = len(producer.sent)
        await t2.on_tally(tally_event(marker(mid="g_1-r1-m0")))        # redelivered marker
        assert len(producer.sent) == before                             # not counted twice
        t2.consumer.current = (tp[0], tp[1], 20)
        await t2.on_tally(tally_event(marker(mid="g_1-r2-m0", answered="A", status="forfeit")))
        last_score = [v["payload"] for topic, _, v in producer.sent if topic == Topics.SCORES_UPDATED][-2]
        assert last_score["player_id"] == "p1" and last_score["total"] == 1250 + 1000
    asyncio.run(run())


def test_api():
    keys = TestKeys()
    with TestClient(create_app(Settings(kafka_enabled=False), verifier=keys.verifier(), use_mongo=False)) as c:
        asyncio.run(c.app.state.repo.save({**calculate(marker(), {"a": "A"}).model_dump(), "room_code": "QKZT"}))
        assert c.get("/api/scoring/matchups/g_1-r1-m0").status_code == 401
        r = c.get("/api/scoring/matchups/g_1-r1-m0", headers=keys.headers())
        assert r.json()["points"] == {"A": 1000, "B": 0}
        assert len(c.get("/api/scoring/games/g_1/matchups", headers=keys.headers()).json()["matchups"]) == 1
        assert c.get("/api/scoring/matchups/nope", headers=keys.headers()).status_code == 404
