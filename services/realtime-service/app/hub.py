"""Websocket hub. Every pod reads every room's events (broadcast consumer) and pushes
them to the sockets it holds; rooms with no local sockets are ignored. A new socket
gets a fresh snapshot from room-service, so any pod can serve any player."""

import asyncio
import logging
from dataclasses import dataclass, field

from fastapi import WebSocket

from punchline_common.auth import CurrentUser
from punchline_common.events import EventEnvelope

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Conn:
    ws: WebSocket
    user: CurrentUser
    role: str            # host | player | audience


@dataclass
class RoomState:
    code: str
    conns: set[Conn] = field(default_factory=set)
    seq: int = 0
    host_id: str = ""
    players: dict[str, str] = field(default_factory=dict)       # id -> nickname
    matchups: list[dict] = field(default_factory=list)          # current round, with authors
    answered: set[tuple[str, str]] = field(default_factory=set)
    voting: str | None = None
    eligible: set[str] = field(default_factory=set)
    voted: set[str] = field(default_factory=set)


def prompts_for(matchups: list[dict], user_id: str, answered: set[tuple[str, str]] | None = None) -> list[dict]:
    out = []
    for m in matchups:
        if user_id in (m.get("player_a"), m.get("player_b")):
            done = (m["matchup_id"], user_id) in (answered or set())
            out.append({"matchup_id": m["matchup_id"], "prompt_text": m["prompt_text"], "answered": done})
    return out


class Hub:
    def __init__(self):
        self.rooms: dict[str, RoomState] = {}

    # ---- connections ----
    def role_in(self, snapshot: dict, user_id: str, view: str = "") -> str | None:
        """The role this socket plays. One account can be both the host and a player (a signed-in
        user hosting on a laptop and playing on a phone), so the client says which screen it is:
        view="host" for the host display, view="player" for a phone. Without a view, host wins."""
        is_host = snapshot["host_id"] == user_id
        if is_host and view != "player":
            return "host"
        if any(p["id"] == user_id and not p.get("left") for p in snapshot["players"]):
            return "player"
        if any(a["id"] == user_id for a in snapshot.get("audience", [])):
            return "audience"
        return "host" if is_host else None

    def attach(self, conn: Conn, snapshot: dict) -> RoomState:
        code = snapshot["room_code"]
        state = self.rooms.get(code)
        if state is None or snapshot["room_seq"] >= state.seq:
            fresh = RoomState(code=code, seq=snapshot["room_seq"], host_id=snapshot["host_id"],
                              players={p["id"]: p["nickname"] for p in snapshot["players"]},
                              matchups=snapshot.get("matchups", []))
            for m in fresh.matchups:
                for slot, key in (("A", "player_a"), ("B", "player_b")):
                    if m.get("answered", {}).get(slot):
                        fresh.answered.add((m["matchup_id"], m[key]))
            cur = snapshot.get("current_matchup")
            if snapshot["phase"] == "VOTING" and cur:
                fresh.voting = cur["matchup_id"]
                match = next((m for m in fresh.matchups if m["matchup_id"] == cur["matchup_id"]), None)
                fresh.eligible = set(match["eligible"]) if match else set()
            if state is not None:
                fresh.conns = state.conns
            state = self.rooms[code] = fresh
        state.conns.add(conn)
        return state

    def detach(self, code: str, conn: Conn) -> None:
        state = self.rooms.get(code)
        if state:
            state.conns.discard(conn)
            if not state.conns:
                del self.rooms[code]

    def personal_snapshot(self, snapshot: dict, state: RoomState, conn: Conn) -> dict:
        data = {k: v for k, v in snapshot.items() if k not in ("matchups", "audience")}
        data["your_role"] = conn.role
        data["your_id"] = conn.user.id
        data["your_nickname"] = state.players.get(conn.user.id, conn.user.nickname)
        data["your_prompts"] = prompts_for(state.matchups, conn.user.id, state.answered) \
            if snapshot["phase"] == "ANSWERING" and conn.role == "player" else []
        if data.get("current_matchup") and snapshot["phase"] == "VOTING":
            data["current_matchup"]["can_vote"] = conn.user.id in state.eligible
        data["answer_progress"] = {"answered": len(state.answered), "total": 2 * len(state.matchups)}
        return data

    # ---- sending ----
    async def _send(self, conn: Conn, message: dict) -> None:
        try:
            await conn.ws.send_json(message)
        except Exception:
            log.debug("send failed; socket will be cleaned up by its reader")

    async def broadcast(self, state: RoomState, type_: str, data: dict, seq: int | None = None) -> None:
        message = {"type": type_, "seq": seq, "data": data}
        await asyncio.gather(*(self._send(c, message) for c in list(state.conns)))

    async def each(self, state: RoomState, type_: str, build, seq: int | None = None) -> None:
        """Send a per-connection message; build(conn) returns data or None to skip."""
        sends = []
        for conn in list(state.conns):
            data = build(conn)
            if data is not None:
                sends.append(self._send(conn, {"type": type_, "seq": seq, "data": data}))
        await asyncio.gather(*sends)

    # ---- Kafka events -> websocket messages ----
    async def on_event(self, event: EventEnvelope) -> None:
        state = self.rooms.get(event.room_code or "")
        if state is None:
            return                            # nobody on this pod is in that room
        p = event.payload
        t = event.event_type
        seq = event.room_seq
        if seq is not None:
            if seq <= state.seq:
                return                        # already reflected in the snapshot
            state.seq = seq

        if t == "player.joined":
            if p.get("role") == "player":
                state.players[p["id"]] = p["nickname"]
            await self.broadcast(state, "player_joined", p, seq)
        elif t == "player.left":
            await self.broadcast(state, "player_left", p, seq)
            if p.get("kicked"):
                await self.remove_user(state, p["player_id"])
        elif t == "room.settings_changed":
            await self.broadcast(state, "settings_changed", p, seq)
        elif t == "game.started":
            state.players = {x["id"]: x["nickname"] for x in p["players"]}
            await self.broadcast(state, "game_started", p, seq)
        elif t == "round.started":
            await self.broadcast(state, "round_started", p, seq)
        elif t == "prompts.assigned":
            state.matchups = p["matchups"]
            state.answered = set()
            await self.each(state, "your_prompts", lambda c: {
                "prompts": prompts_for(state.matchups, c.user.id), "deadline": p.get("answer_deadline"),
            } if c.role == "player" else None, seq)
            await self.broadcast(state, "answer_progress", {"answered": 0, "total": 2 * len(state.matchups)})
        elif t == "answer.submitted":
            state.answered.add((p["matchup_id"], p["player_id"]))
            await self.broadcast(state, "answer_progress",
                                 {"answered": len(state.answered), "total": 2 * len(state.matchups),
                                  "player_id": p["player_id"]})
        elif t == "answering.closed":
            await self.broadcast(state, "answering_closed", p, seq)
        elif t == "voting.opened":
            state.voting = p["matchup_id"]
            state.eligible = set(p["eligible_voters"])
            state.voted = set()
            base = {k: p[k] for k in ("matchup_id", "prompt_text", "answers", "index", "count")}
            base["deadline"] = p["vote_deadline"]
            await self.each(state, "voting_opened", lambda c: {**base, "can_vote": c.user.id in state.eligible}, seq)
            await self.broadcast(state, "vote_progress", {"voted": 0, "eligible": len(state.eligible)})
        elif t == "vote.cast":
            if p["matchup_id"] == state.voting:
                state.voted.add(p["voter_id"])
                await self.broadcast(state, "vote_progress", {"voted": len(state.voted), "eligible": len(state.eligible)})
        elif t == "voting.closed":
            state.voting = None
            await self.broadcast(state, "voting_closed", p, seq)
        elif t == "matchup.result":
            names = {s: state.players.get(a) for s, a in p["authors"].items() if a}
            await self.broadcast(state, "matchup_result", {**p, "nicknames": names})
        elif t == "matchup.revealed":
            await self.broadcast(state, "leaderboard", {"standings": p["standings"],
                                                        "deadline": p.get("reveal_deadline")}, seq)
        elif t == "round.ended":
            await self.broadcast(state, "round_ended", p, seq)
        elif t == "game.over":
            await self.broadcast(state, "game_over", p, seq)
        elif t == "room.closed":
            await self.broadcast(state, "room_closed", {}, seq)
            for conn in list(state.conns):
                try:
                    await conn.ws.close(code=4410)
                except Exception:
                    pass

    async def remove_user(self, state: RoomState, user_id: str) -> None:
        """A kicked player: say so, then close their sockets (4409) so the page stops showing the game."""
        for conn in [c for c in state.conns if c.user.id == user_id]:
            await self._send(conn, {"type": "kicked", "seq": None, "data": {}})
            try:
                await conn.ws.close(code=4409)
            except Exception:
                pass
            state.conns.discard(conn)

    def connections(self) -> dict:
        return {code: {"sockets": len(s.conns),
                       "by_role": {r: sum(1 for c in s.conns if c.role == r) for r in ("host", "player", "audience")}}
                for code, s in self.rooms.items()}
