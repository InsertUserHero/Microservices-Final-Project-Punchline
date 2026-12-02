import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.consumers import make_handler
from app.main import create_app
from app.schemas import PromptIn, prompt_id
from app.seed import load_prompts
from punchline_common.events import EventEnvelope
from punchline_common.testing import TestKeys

keys = TestKeys()


class FakePrompts:
    def __init__(self, prompts: list[PromptIn]):
        self.docs = {
            prompt_id(p.text): {"_id": prompt_id(p.text), **p.model_dump(), "active": True, "source": "seed",
                                "times_used": 0, "sweeps": 0, "recent_matchups": []}
            for p in prompts
        }

    async def random(self, count, pack, family_friendly, exclude):
        pool = [d for d in self.docs.values() if d["active"] and d["_id"] not in exclude
                and (not pack or d["pack"] == pack) and (not family_friendly or d["family_friendly"])]
        return pool[:count]

    async def packs(self):
        return [{"name": "classic", "prompt_count": len(self.docs), "family_friendly_count": 0}]

    async def get(self, pid):
        return self.docs.get(pid)

    async def deactivate(self, pid):
        if pid in self.docs:
            self.docs[pid]["active"] = False
        return self.docs.get(pid)

    async def record_result(self, pid, matchup_id, sweep, margin):
        doc = self.docs[pid]
        if matchup_id in doc["recent_matchups"]:
            return False
        doc["recent_matchups"].append(matchup_id)
        doc["times_used"] += 1
        doc["sweeps"] += int(sweep)
        return True


@pytest.fixture
def client():
    fake = FakePrompts(load_prompts())
    app = create_app(Settings(kafka_enabled=False), prompts=fake, verifier=keys.verifier())
    with TestClient(app) as c:
        c.fake = fake
        yield c


def test_seed_file_is_valid_and_unique():
    prompts = load_prompts()
    assert len(prompts) >= 60
    ids = [prompt_id(p.text) for p in prompts]
    assert len(ids) == len(set(ids)), "duplicate prompt text in prompts.json"
    assert sum(p.family_friendly for p in prompts) >= 50


def test_random_is_service_only_and_honours_exclusions(client):
    url = "/internal/prompts/random?count=4&family_friendly=true"
    assert client.get(url, headers=keys.headers("player")).status_code == 403
    assert client.get(url, headers=keys.headers("admin")).status_code == 403

    first = client.get(url, headers=keys.headers("service")).json()["prompts"]
    assert len(first) == 4
    seen = ",".join(p["id"] for p in first)
    second = client.get(f"{url}&exclude={seen}", headers=keys.headers("service")).json()["prompts"]
    assert not {p["id"] for p in first} & {p["id"] for p in second}


def test_packs_for_players_and_admin_crud(client):
    assert client.get("/api/prompts/packs", headers=keys.headers("player")).status_code == 200
    pid = next(iter(client.fake.docs))
    assert client.get(f"/api/prompts/{pid}", headers=keys.headers("player")).status_code == 403
    assert client.get(f"/api/prompts/{pid}", headers=keys.headers("admin")).json()["id"] == pid
    gone = client.delete(f"/api/prompts/{pid}", headers=keys.headers("admin")).json()
    assert gone["active"] is False
    assert client.get("/api/prompts/p_missing", headers=keys.headers("admin")).status_code == 404


def test_result_consumer_is_idempotent(client):
    pid = next(iter(client.fake.docs))
    handler = make_handler(client.app)
    event = EventEnvelope.new("matchup.result", {
        "matchup_id": "g_1-r1-m0", "prompt_id": pid, "round": 1, "status": "scored",
        "votes": {"A": 3, "B": 0}, "authors": {"A": "u_1", "B": "u_2"},
        "points": {"A": 1250, "B": 0}, "sweep": True, "winner_id": "u_1",
    }, producer="scoring-service", room_code="QKZT")
    asyncio.run(handler(event))
    asyncio.run(handler(event))  # redelivered
    assert client.fake.docs[pid]["times_used"] == 1
    assert client.fake.docs[pid]["sweeps"] == 1
