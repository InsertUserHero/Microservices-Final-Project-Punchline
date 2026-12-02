"""Bot players that drive the real stack through the gateway (REST + websockets)."""

import asyncio
import json
import math
import random
import subprocess
import time

import httpx
import websockets

BASE = "http://localhost:8080"
WS_BASE = "ws://localhost:8080"


class Bot:
    def __init__(self, client: httpx.AsyncClient, nickname: str):
        self.client = client
        self.nickname = nickname
        self.token = ""
        self.id = ""

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    async def login(self) -> "Bot":
        r = await self.client.post("/api/auth/guest", json={"nickname": self.nickname})
        r.raise_for_status()
        self.token, self.id = r.json()["access_token"], r.json()["user_id"]
        return self

    async def post(self, path, body=None):
        return await self.client.post(path, json=body, headers=self.headers)

    async def get(self, path, **params):
        return await self.client.get(path, params=params, headers=self.headers)


class Watcher:
    """Collects every websocket message one connection receives."""

    def __init__(self, bot: Bot, code: str):
        self.bot, self.code = bot, code
        self.messages: list[dict] = []
        self.event = asyncio.Event()
        self.task: asyncio.Task | None = None

    async def start(self):
        self.ws = await websockets.connect(f"{WS_BASE}/ws/rooms/{self.code}?token={self.bot.token}")
        self.task = asyncio.create_task(self._read())
        await self.wait_for("snapshot")
        return self

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg["type"] == "ping":
                    await self.ws.send(json.dumps({"type": "pong"}))
                    continue
                self.messages.append(msg)
                self.event.set()
        except websockets.ConnectionClosed:
            pass

    async def wait_for(self, type_, after: int = 0, timeout: float = 60, where=None) -> tuple[int, dict]:
        deadline = time.monotonic() + timeout
        while True:
            for i in range(after, len(self.messages)):
                m = self.messages[i]
                if m["type"] == type_ and (where is None or where(m["data"])):
                    return i, m
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                seen = [m["type"] for m in self.messages[after:]]
                raise TimeoutError(f"no {type_} within {timeout}s; saw {seen}")
            self.event.clear()
            try:
                await asyncio.wait_for(self.event.wait(), remaining)
            except asyncio.TimeoutError:
                pass

    async def close(self):
        await self.ws.close()
        if self.task:
            await self.task


def expected_points(votes: dict[str, int], multiplier: int) -> dict[str, int]:
    pool = 1000 * multiplier
    total = votes["A"] + votes["B"]
    if not total:
        return {"A": 0, "B": 0}
    pts = {s: int(math.floor(pool * votes[s] / total / 10 + 0.5)) * 10 for s in "AB"}
    if total >= 2 and (votes["A"] == 0 or votes["B"] == 0):
        pts["A" if votes["A"] else "B"] += 250 * multiplier
    return pts


async def answer_all(players: list[Bot], code: str, skip: set[str] = frozenset()) -> int:
    """Every player answers each of their prompts (except players in `skip`)."""
    sent = 0
    for p in players:
        if p.id in skip:
            continue
        mine = (await p.get(f"/api/rooms/{code}/my-prompts")).json()["prompts"]
        for prompt in mine:
            r = await p.post("/api/input/answers", {"room_code": code, "matchup_id": prompt["matchup_id"],
                                                    "text": f"{p.nickname} says {random.randint(1, 999)}"})
            assert r.status_code in (202, 409), r.text
            sent += r.status_code == 202
    return sent


def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True, capture_output=True)


async def wait_ready(port: int, timeout: float = 90) -> None:
    async with httpx.AsyncClient() as c:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if (await c.get(f"http://localhost:{port}/ready")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
    raise TimeoutError(f"service on :{port} not ready")
