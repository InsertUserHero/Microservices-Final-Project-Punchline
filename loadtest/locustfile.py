"""Punchline load test.

One Locust "user" is one whole ROOM: a host plus --players-per-room players (8 by default),
each with its own guest token, HTTP session and websocket, all running concurrently in
gevent greenlets. So `-u 40` means 40 rooms = 320 simulated players.

Every player behaves like a fast human: it answers its prompts and votes on every matchup it
may vote on, each after a 0-1 s random pause. Rooms use load-test timers (10 s answering,
5 s voting, 1 s reveal) and AI players stay off, so LLM calls never skew the numbers.

Measured (all appear in Locust's stats and CSVs):
  POST /api/input/answers, POST /api/input/votes   HTTP latency of the scaled path
  WS e2e: voting closed -> result                   Kafka pipeline latency (see below)
  WS connect                                         time to open a socket and get the snapshot
  plus the room setup calls (guest token, create, join, start)

End-to-end latency: when voting closes, room-service waits a fixed 1 s grace, puts the tally
marker on Kafka, scoring-service tallies, room-service applies the result and realtime-service
pushes it. We time `voting_closed` -> `matchup_result` on one player's socket per room (both
on the laptop's clock, so no clock skew) and subtract the 1 s grace.

Run it with loadtest/run-steps.ps1, or by hand:
  locust -f loadtest/locustfile.py --host http://localhost:8080 --headless -u 2 -r 1 -t 60s
"""

import json
import logging
import random
import time

import gevent
import websocket
from locust import User, events, task
from locust.clients import HttpSession
from locust.exception import StopUser

log = logging.getLogger("punchline")

TALLY_GRACE_S = 1.0          # room-service's fixed wait before the tally marker (TALLY_GRACE_SECONDS)
E2E_NAME = "WS e2e: voting closed -> result"


@events.init_command_line_parser.add_listener
def _(parser):
    parser.add_argument("--players-per-room", type=int, default=8, help="Players per room (3-8)")
    parser.add_argument("--audience", type=int, default=0, help="Extra vote-only audience members per room")
    parser.add_argument("--rounds", type=int, default=5, help="Rounds per game (1-5); a finished game is rematched")
    parser.add_argument("--answer-seconds", type=int, default=10)
    parser.add_argument("--vote-seconds", type=int, default=5)


def ws_url(host: str, code: str, token: str, view: str) -> str:
    base = host.replace("https://", "wss://").replace("http://", "ws://").rstrip("/")
    return f"{base}/ws/rooms/{code}?token={token}&view={view}"


def fire(env, name: str, ms: float, exc: Exception | None = None, kind: str = "WS") -> None:
    env.events.request.fire(request_type=kind, name=name, response_time=ms, response_length=0,
                            exception=exc, context={})


class Person:
    """One guest (host, player or audience member) with its own HTTP session and socket."""

    def __init__(self, user: "RoomUser", nickname: str):
        self.user = user
        self.env = user.environment
        self.nickname = nickname
        self.http = HttpSession(base_url=user.host, request_event=self.env.events.request, user=user)
        self.token = ""
        self.id = ""
        self.ws: websocket.WebSocket | None = None

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def login(self) -> None:
        with self.http.post("/api/auth/guest", json={"nickname": self.nickname},
                            name="POST /api/auth/guest", catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"{r.status_code}")
                raise StopUser()
            body = r.json()
            self.token, self.id = body["access_token"], body["user_id"]

    def post(self, path: str, name: str, body: dict | None = None, ok=(200, 201, 202)):
        """POST and record it. Statuses in `ok` count as success; 409/410 races count as
        success too but are listed under '<name> (409/410)' so they stay visible."""
        with self.http.post(path, json=body, headers=self.headers(), name=name, catch_response=True) as r:
            if r.status_code in ok:
                r.success()
            elif r.status_code in (409, 410):
                r.request_meta["name"] = f"{name} ({r.status_code})"
                r.success()
            else:
                r.failure(f"{r.status_code}: {r.text[:120]}")
            return r

    def connect(self, code: str, view: str) -> None:
        started = time.perf_counter()
        try:
            self.ws = websocket.create_connection(ws_url(self.user.host, code, self.token, view), timeout=30)
            first = json.loads(self.ws.recv())
            if first.get("type") != "snapshot":
                raise RuntimeError(f"expected snapshot, got {first.get('type')}")
        except Exception as exc:
            fire(self.env, "WS connect", (time.perf_counter() - started) * 1000, exc)
            raise StopUser()
        fire(self.env, "WS connect", (time.perf_counter() - started) * 1000)
        self.ws.settimeout(None)

    def messages(self):
        """Yield every non-ping message until the socket closes."""
        while True:
            try:
                raw = self.ws.recv()
            except Exception:
                return
            if not raw:
                return
            msg = json.loads(raw)
            if msg.get("type") == "ping":
                try:
                    self.ws.send(json.dumps({"type": "pong"}))
                except Exception:
                    return
                continue
            yield msg

    def close(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass


class RoomUser(User):
    """One room: a host and its players (and optional audience) playing games back to back."""

    def on_start(self):
        o = self.environment.parsed_options
        self.n_players = max(3, min(8, o.players_per_room))
        self.n_audience = max(0, o.audience)
        self.settings = {"rounds": max(1, min(5, o.rounds)), "answer_seconds": o.answer_seconds,
                         "vote_seconds": o.vote_seconds, "reveal_seconds": 1, "round_end_seconds": 1,
                         "ai_fill": "off"}
        self.people: list[Person] = []
        self.greenlets: list[gevent.Greenlet] = []

    @task
    def play_room(self):
        host = Person(self, "LoadHost")
        self.people.append(host)
        host.login()
        r = host.post("/api/rooms", "POST /api/rooms", self.settings, ok=(201,))
        if r.status_code != 201:
            raise StopUser()
        code = r.json()["room_code"]

        players = [Person(self, f"P{i}") for i in range(self.n_players)]
        audience = [Person(self, f"A{i}") for i in range(self.n_audience)]
        self.people += players + audience
        for p in players:
            p.login()
            p.post(f"/api/rooms/{code}/join", "POST /api/rooms/{code}/join")
            p.connect(code, "player")
        host.connect(code, "host")

        r = host.post(f"/api/rooms/{code}/start", "POST /api/rooms/{code}/start")
        if r.status_code != 200:
            raise StopUser()
        for a in audience:   # joining after the start makes them audience
            a.login()
            a.post(f"/api/rooms/{code}/join", "POST /api/rooms/{code}/join")
            a.connect(code, "player")

        # players[0] reports end-to-end latency once per matchup for the room
        self.greenlets = [gevent.spawn(self.play, p, code, reporter=(i == 0))
                          for i, p in enumerate(players + audience)]
        self.greenlets.append(gevent.spawn(self.host_loop, host, code))
        gevent.joinall(self.greenlets)    # runs until the test stops (greenlets are killed)

    # ---------------------------------------------------------------- behaviour

    def host_loop(self, host: Person, code: str):
        """Keep the room busy: start a rematch whenever a game ends."""
        for msg in host.messages():
            if msg["type"] == "game_over":
                gevent.sleep(1)
                host.post(f"/api/rooms/{code}/rematch", "POST /api/rooms/{code}/rematch")
            elif msg["type"] == "room_closed":
                return

    def play(self, me: Person, code: str, reporter: bool):
        closed_at = None
        for msg in me.messages():
            t, d = msg["type"], msg.get("data") or {}
            if t == "your_prompts":
                gevent.spawn(self.answer_all, me, code, d.get("prompts", []))
            elif t == "voting_opened" and d.get("can_vote"):
                gevent.spawn(self.vote, me, code, d["matchup_id"])
            elif t == "voting_closed":
                closed_at = time.perf_counter()
            elif t == "matchup_result" and reporter and closed_at is not None:
                ms = (time.perf_counter() - closed_at - TALLY_GRACE_S) * 1000
                fire(self.environment, E2E_NAME, max(ms, 0.0))
                closed_at = None
            elif t in ("room_closed", "kicked"):
                return

    def answer_all(self, me: Person, code: str, prompts: list[dict]):
        for p in prompts:
            if p.get("answered"):
                continue
            gevent.sleep(random.uniform(0, 1))
            me.post("/api/input/answers", "POST /api/input/answers",
                    {"room_code": code, "matchup_id": p["matchup_id"],
                     "text": f"{me.nickname} says {random.randint(1, 9999)}"})

    def vote(self, me: Person, code: str, matchup_id: str):
        gevent.sleep(random.uniform(0, 1))
        me.post("/api/input/votes", "POST /api/input/votes",
                {"room_code": code, "matchup_id": matchup_id, "answer_slot": random.choice("AB")})

    def on_stop(self):
        gevent.killall(self.greenlets, block=False)
        for p in self.people:
            p.close()
