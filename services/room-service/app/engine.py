"""GameEngine: the game state machine. room-service is the only owner of game state.

Phases: LOBBY -> ANSWERING -> (VOTING -> TALLYING -> MATCHUP_RESULT) per matchup
        -> ROUND_END -> next round or GAME_OVER -> (rematch -> ANSWERING) or CLOSED

Every transition emits a game.events message. Each room has a lock, so HTTP calls,
Kafka handlers and timers never change the same room at the same time.
"""

import asyncio
import logging
import random
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from punchline_common.auth import CurrentUser
from punchline_common.errors import ApiError
from punchline_common.events import EventEnvelope, TallyRequested, Topics

from .config import MAX_AUDIENCE, MAX_PLAYERS, MIN_PLAYERS, RoomSettings, Settings, SettingsPatch
from .store import RoomStore, iso, now, parse_iso

log = logging.getLogger(__name__)

PHASE_TIMERS = {"answering_end", "voting_end", "tally", "result_timeout", "reveal_end", "round_end_end", "room_expire"}


class GameEngine:
    def __init__(self, store: RoomStore, producer, settings: Settings, prompts, ai=None):
        self.store = store
        self.producer = producer
        self.settings = settings
        self.prompts = prompts        # ServiceClient for prompt-service
        self.ai = ai                  # ServiceClient for ai-player-service, or None
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self.voters: dict[str, set[str]] = {}   # matchup_id -> voter ids (memory only)

    # ------------------------------------------------------------------ helpers

    @asynccontextmanager
    async def locked(self, code: str):
        code = code.upper()
        lock = self._locks.setdefault(code, asyncio.Lock())
        async with lock:
            room = self.store.get(code)
            if room is None:
                raise ApiError(404, "ROOM_NOT_FOUND", f"Room {code} does not exist.")
            yield room

    async def emit(self, room: dict, event_type: str, payload: dict) -> None:
        room["room_seq"] += 1
        game = room.get("game") or {}
        event = EventEnvelope.new(
            event_type, payload, producer=self.settings.service_name,
            room_code=room["room_code"], game_id=game.get("game_id"), room_seq=room["room_seq"],
        )
        await self.producer.send(Topics.GAME_EVENTS, event, key=room["room_code"])

    @staticmethod
    def active_players(room: dict) -> list[dict]:
        return [p for p in room["players"] if not p.get("left")]

    @staticmethod
    def nickname(room: dict, player_id: str | None) -> str | None:
        for p in room["players"] + room["audience"]:
            if p["id"] == player_id:
                return p["nickname"]
        return None

    @staticmethod
    def current_matchup(room: dict) -> dict | None:
        game = room.get("game")
        if not game or game["matchup_index"] >= len(game["matchups"]):
            return None
        return game["matchups"][game["matchup_index"]]

    def standings(self, room: dict) -> list[dict]:
        game = room.get("game") or {}
        totals = game.get("standings", {})
        rows = [{"player_id": p["id"], "nickname": p["nickname"], "is_ai": p.get("is_ai", False),
                 "score": totals.get(p["id"], 0)} for p in room["players"]]
        rows.sort(key=lambda r: -r["score"])
        rank, last = 0, None
        for i, row in enumerate(rows):
            if row["score"] != last:
                rank, last = i + 1, row["score"]
            row["rank"] = rank          # ties share the place
        return rows

    # ------------------------------------------------------------------ timers

    async def schedule(self, room: dict, kind: str, seconds: float, ref: str | None = None) -> None:
        due = now() + timedelta(seconds=seconds)
        timer = await self.store.add_timer(room["room_code"], kind, due, ref)
        if kind in PHASE_TIMERS:
            room["timer_id"] = timer["_id"]
            # the room-expiry timer is housekeeping, not a countdown players see
            room["deadline"] = None if kind == "room_expire" else iso(due)
        self._start_timer_task(timer)

    def _start_timer_task(self, timer: dict) -> None:
        delay = max(0.0, (parse_iso(timer["due_at"]) - now()).total_seconds())

        async def run():
            await asyncio.sleep(delay)
            await self.fire(timer)

        self._tasks[timer["_id"]] = asyncio.create_task(run(), name=f"timer:{timer['kind']}")

    async def cancel_phase_timer(self, room: dict) -> None:
        timer_id = room.get("timer_id")
        if timer_id:
            await self.store.claim_timer(timer_id)
            task = self._tasks.pop(timer_id, None)
            if task and task is not asyncio.current_task():
                task.cancel()
            room["timer_id"] = None

    async def resume_timers(self) -> int:
        timers = await self.store.pending_timers()
        for timer in timers:
            self._start_timer_task(timer)
        return len(timers)

    async def expire_orphans(self) -> int:
        """Rooms loaded at startup that wait in the lobby or after a game with no expiry
        timer (e.g. created before idle timeouts existed) get one now."""
        pending = {t["_id"] for t in await self.store.pending_timers()}
        fixed = 0
        for room in list(self.store.rooms.values()):
            if room["phase"] in ("LOBBY", "GAME_OVER") and room.get("timer_id") not in pending:
                minutes = self.settings.lobby_idle_minutes if room["phase"] == "LOBBY" else self.settings.room_expire_minutes
                room["timer_id"] = None
                await self.schedule(room, "room_expire", minutes * 60)
                await self.store.save(room)
                fixed += 1
        return fixed

    async def fire(self, timer: dict) -> None:
        self._tasks.pop(timer["_id"], None)
        try:
            async with self.locked(timer["room_code"]) as room:
                if room.get("timer_id") != timer["_id"]:
                    return              # superseded by an early transition
                if not await self.store.claim_timer(timer["_id"]):
                    return
                room["timer_id"] = None
                await self._on_timer(room, timer["kind"])
                await self.store.save(room)
        except ApiError:
            return                      # room closed meanwhile
        except Exception:
            log.exception("timer %s failed", timer["kind"])

    async def _on_timer(self, room: dict, kind: str) -> None:
        if kind == "answering_end":
            await self._close_answering(room)
        elif kind == "voting_end":
            await self._close_voting(room)
        elif kind == "tally":
            await self._request_tally(room)
        elif kind == "result_timeout":
            await self._apply_result(room, None)
        elif kind == "reveal_end":
            room["game"]["matchup_index"] += 1
            await self._open_next(room)
        elif kind == "round_end_end":
            if room["game"]["round"] < room["settings"]["rounds"]:
                await self._start_round(room, room["game"]["round"] + 1)
            else:
                await self._game_over(room)
        elif kind == "room_expire":
            await self._close_room(room, "expired")

    async def _close_room(self, room: dict, reason: str) -> None:
        await self.cancel_phase_timer(room)
        room["phase"] = "CLOSED"
        await self.emit(room, "room.closed", {"reason": reason})
        await self.store.close(room)

    async def _touch_lobby(self, room: dict) -> None:
        """(Re)start the idle timer of a room waiting in the lobby, so abandoned rooms close."""
        if room["phase"] == "LOBBY":
            await self.cancel_phase_timer(room)
            await self.schedule(room, "room_expire", self.settings.lobby_idle_minutes * 60)

    async def close(self, code: str, host: CurrentUser) -> None:
        """Host closes the room. Only between games, so a running game is never cut off."""
        async with self.locked(code) as room:
            self.require_host(room, host)
            if room["phase"] not in ("LOBBY", "GAME_OVER"):
                raise ApiError(409, "GAME_IN_PROGRESS", "A room can only be closed before or after a game.")
            await self._close_room(room, "closed_by_host")

    # ------------------------------------------------------------------ lobby

    async def create_room(self, host: CurrentUser, settings: RoomSettings) -> dict:
        code = self.store.new_code()
        room = {
            "_id": "r_" + secrets.token_hex(6),
            "room_code": code,
            "active": True,
            "host_id": host.id,
            "host_nickname": host.nickname,
            "phase": "LOBBY",
            "room_seq": 0,
            "settings": settings.model_dump(),
            "players": [],
            "audience": [],
            "game": None,
            "past_game_ids": [],
            "deadline": None,
            "timer_id": None,
            "created_at": iso(now()),
        }
        self.store.rooms[code] = room
        await self.emit(room, "room.created", {"host_id": host.id, "settings": room["settings"]})
        await self._touch_lobby(room)
        await self.store.save(room)
        return room

    @staticmethod
    def _unique_nickname(room: dict, nickname: str) -> str:
        taken = {p["nickname"].lower() for p in room["players"] + room["audience"]}
        if nickname.lower() not in taken:
            return nickname
        n = 2
        while f"{nickname}{n}".lower() in taken:
            n += 1
        return f"{nickname}{n}"

    async def join(self, code: str, user: CurrentUser) -> dict:
        async with self.locked(code) as room:
            if user.id in room.get("kicked", []):
                raise ApiError(403, "KICKED", "The host removed you from this room.")
            for p in room["players"]:
                if p["id"] == user.id:
                    p["left"] = False
                    return {"role": "player", "player_id": user.id, "nickname": p["nickname"]}
            for a in room["audience"]:
                if a["id"] == user.id:
                    return {"role": "audience", "player_id": user.id, "nickname": a["nickname"]}
            if room["phase"] in ("GAME_OVER", "CLOSED"):
                raise ApiError(410, "ROOM_FINISHED", "This game has finished.")
            nickname = self._unique_nickname(room, user.nickname)
            entry = {"id": user.id, "nickname": nickname, "is_ai": user.is_ai}
            if room["phase"] == "LOBBY" and len(self.active_players(room)) < MAX_PLAYERS:
                role = "player"
                room["players"].append({**entry, "left": False})
            elif len(room["audience"]) < MAX_AUDIENCE:
                role = "audience"
                room["audience"].append(entry)
            else:
                raise ApiError(409, "ROOM_FULL", "This room is full.")
            await self.emit(room, "player.joined", {**entry, "role": role})
            await self._touch_lobby(room)
            await self.store.save(room)
            return {"role": role, "player_id": user.id, "nickname": nickname}

    async def leave(self, code: str, user_id: str, kicked: bool = False) -> None:
        async with self.locked(code) as room:
            await self._remove(room, user_id, kicked)
            await self._touch_lobby(room)
            await self.store.save(room)

    async def _remove(self, room: dict, user_id: str, kicked: bool) -> None:
        if kicked:
            room.setdefault("kicked", []).append(user_id)   # cannot rejoin this room
        for a in list(room["audience"]):
            if a["id"] == user_id:
                room["audience"].remove(a)
                await self.emit(room, "player.left", {"player_id": user_id, "role": "audience", "kicked": kicked})
                return
        for p in list(room["players"]):
            if p["id"] == user_id:
                if room["phase"] == "LOBBY":
                    room["players"].remove(p)
                else:
                    p["left"] = True        # keeps their answers and score in this game
                await self.emit(room, "player.left", {"player_id": user_id, "role": "player", "kicked": kicked})
                return
        raise ApiError(404, "NOT_IN_ROOM", "That player is not in this room.")

    def require_host(self, room: dict, user: CurrentUser) -> None:
        if room["host_id"] != user.id:
            raise ApiError(403, "NOT_HOST", "Only the host can do that.")

    async def kick(self, code: str, host: CurrentUser, player_id: str) -> None:
        async with self.locked(code) as room:
            self.require_host(room, host)
            await self._remove(room, player_id, kicked=True)
            await self._touch_lobby(room)
            await self.store.save(room)

    async def update_settings(self, code: str, host: CurrentUser, patch: SettingsPatch) -> dict:
        async with self.locked(code) as room:
            self.require_host(room, host)
            if room["phase"] not in ("LOBBY", "GAME_OVER"):
                raise ApiError(409, "GAME_IN_PROGRESS", "Settings can only change between games.")
            room["settings"] = RoomSettings(**{**room["settings"], **patch.model_dump(exclude_none=True)}).model_dump()
            await self.emit(room, "room.settings_changed", {"settings": room["settings"]})
            await self._touch_lobby(room)
            await self.store.save(room)
            return room["settings"]

    async def add_ai_player(self, code: str, host: CurrentUser, persona: str | None = None) -> dict:
        async with self.locked(code) as room:
            self.require_host(room, host)
            if room["phase"] != "LOBBY":
                raise ApiError(409, "GAME_IN_PROGRESS", "AI players can only join in the lobby.")
            if len(self.active_players(room)) >= MAX_PLAYERS:
                raise ApiError(409, "ROOM_FULL", "The room already has 8 players.")
            player = await self._create_ai(room, persona)
            await self.store.save(room)
            return player

    async def _create_ai(self, room: dict, persona: str | None = None) -> dict:
        if self.ai is None:
            raise ApiError(409, "AI_UNAVAILABLE", "AI players are not available on this server.")
        body = {"room_code": room["room_code"]}
        if persona:
            body["persona"] = persona
        ai = await self.ai.post("/internal/ai/players", json=body)
        entry = {"id": ai["player_id"], "nickname": self._unique_nickname(room, ai["nickname"]), "is_ai": True}
        room["players"].append({**entry, "left": False})
        await self.emit(room, "player.joined", {**entry, "role": "player", "persona": ai.get("persona")})
        return entry

    async def _fill_with_ai(self, room: dict) -> None:
        mode = room["settings"]["ai_fill"]
        target = {"minimum": MIN_PLAYERS, "full": MAX_PLAYERS}.get(mode, 0)
        missing = target - len(self.active_players(room))
        if missing <= 0 or mode == "off":
            return
        if self.ai is None:
            log.warning("ai_fill=%s but ai-player-service is not configured", mode)
            return
        for _ in range(missing):
            await self._create_ai(room)

    # ------------------------------------------------------------------ game

    async def start(self, code: str, host: CurrentUser, rematch: bool = False) -> dict:
        async with self.locked(code) as room:
            self.require_host(room, host)
            if rematch:
                if room["phase"] != "GAME_OVER":
                    raise ApiError(409, "GAME_IN_PROGRESS", "A rematch starts after the game is over.")
                await self.cancel_phase_timer(room)
                room["players"] = self.active_players(room)
            elif room["phase"] != "LOBBY":
                raise ApiError(409, "ALREADY_STARTED", "The game has already started.")
            else:
                await self.cancel_phase_timer(room)     # the lobby idle timer
            await self._fill_with_ai(room)
            players = self.active_players(room)
            if len(players) < MIN_PLAYERS:
                raise ApiError(409, "NOT_ENOUGH_PLAYERS",
                               f"Need at least {MIN_PLAYERS} players (have {len(players)}). Turn on AI fill or wait for more.")
            if room.get("game"):
                room["past_game_ids"].append(room["game"]["game_id"])
            room["game"] = {
                "game_id": "g_" + secrets.token_hex(5),
                "round": 0,
                "multiplier": 1,
                "matchup_index": 0,
                "matchups": [],
                "seen_prompts": (room.get("game") or {}).get("seen_prompts", []),
                "standings": {p["id"]: 0 for p in players},
                "started_at": iso(now()),
            }
            await self.emit(room, "game.started", {
                "game_id": room["game"]["game_id"],
                "players": [{"id": p["id"], "nickname": p["nickname"], "is_ai": p.get("is_ai", False)} for p in players],
                "audience": len(room["audience"]),
                "settings": room["settings"],
            })
            await self._start_round(room, 1)
            await self.store.save(room)
            return {"game_id": room["game"]["game_id"]}

    async def skip(self, code: str, host: CurrentUser) -> None:
        async with self.locked(code) as room:
            self.require_host(room, host)
            timer_id = room.get("timer_id")
            if not timer_id or room["phase"] in ("LOBBY", "GAME_OVER", "TALLYING"):
                raise ApiError(409, "NOTHING_TO_SKIP", "There is no timer to skip right now.")
            kind = next((k for k in PHASE_TIMERS if room["phase"] == self._phase_for(k)), None)
            await self.cancel_phase_timer(room)
            if kind:
                await self._on_timer(room, kind)
            await self.store.save(room)

    @staticmethod
    def _phase_for(kind: str) -> str:
        return {"answering_end": "ANSWERING", "voting_end": "VOTING", "reveal_end": "MATCHUP_RESULT",
                "round_end_end": "ROUND_END"}.get(kind, "")

    async def _draw_prompts(self, room: dict, count: int) -> list[dict]:
        s = room["settings"]
        params = {"count": count, "family_friendly": str(s["family_friendly"]).lower()}
        if s.get("pack"):
            params["pack"] = s["pack"]
        seen = room["game"]["seen_prompts"][-300:]
        prompts = (await self.prompts.get("/internal/prompts/random", params={**params, "exclude": ",".join(seen)}))["prompts"]
        if len(prompts) < count:   # the pack ran out of unseen prompts: allow repeats
            prompts = (await self.prompts.get("/internal/prompts/random", params=params))["prompts"]
        if len(prompts) < count:
            raise ApiError(409, "NOT_ENOUGH_PROMPTS", "The prompt pack is too small for this many players.")
        return prompts

    async def _start_round(self, room: dict, round_no: int) -> None:
        game = room["game"]
        players = self.active_players(room)
        if len(players) < 2:
            await self._game_over(room)
            return
        prompts = await self._draw_prompts(room, len(players))
        random.shuffle(players)
        n = len(players)
        game["round"] = round_no
        game["multiplier"] = 2 if round_no == room["settings"]["rounds"] and round_no > 1 else 1
        game["matchup_index"] = 0
        game["matchups"] = []
        for i, prompt in enumerate(prompts):
            game["matchups"].append({
                "matchup_id": f"{game['game_id']}-r{round_no}-m{i}",
                "prompt_id": prompt["id"],
                "prompt_text": prompt["text"],
                "player_a": players[i]["id"],
                "player_b": players[(i + 1) % n]["id"],
                "answers": {"A": None, "B": None},
                "status": None,
                "eligible": [],
                "result": None,
            })
            game["seen_prompts"].append(prompt["id"])
        room["phase"] = "ANSWERING"
        await self.schedule(room, "answering_end", room["settings"]["answer_seconds"])
        await self.emit(room, "round.started", {
            "round": round_no, "rounds": room["settings"]["rounds"],
            "multiplier": game["multiplier"], "answer_deadline": room["deadline"],
        })
        await self.emit(room, "prompts.assigned", {
            "round": round_no,
            "answer_deadline": room["deadline"],
            "matchups": [{k: m[k] for k in ("matchup_id", "prompt_id", "prompt_text", "player_a", "player_b")}
                         for m in game["matchups"]],
        })

    async def _close_answering(self, room: dict) -> None:
        game = room["game"]
        missing = []
        for m in game["matchups"]:
            have = {slot for slot in ("A", "B") if m["answers"][slot]}
            for slot in ("A", "B"):
                if slot not in have:
                    missing.append({"matchup_id": m["matchup_id"], "player_id": m[f"player_{slot.lower()}"]})
            m["status"] = "scored" if len(have) == 2 else "forfeit" if have else "void"
        await self.emit(room, "answering.closed", {"round": game["round"], "missing": missing})
        game["matchup_index"] = 0
        await self._open_next(room)

    async def _open_next(self, room: dict) -> None:
        game = room["game"]
        if game["matchup_index"] >= len(game["matchups"]):
            room["phase"] = "ROUND_END"
            await self.schedule(room, "round_end_end", room["settings"]["round_end_seconds"])
            await self.emit(room, "round.ended", {"round": game["round"], "standings": self.standings(room),
                                                  "deadline": room["deadline"]})
            return
        m = game["matchups"][game["matchup_index"]]
        authors = {m["player_a"], m["player_b"]}
        m["eligible"] = [p["id"] for p in self.active_players(room) if p["id"] not in authors] + \
                        [a["id"] for a in room["audience"]]
        if m["status"] == "scored" and m["eligible"]:
            room["phase"] = "VOTING"
            self.voters[m["matchup_id"]] = set()
            await self.schedule(room, "voting_end", room["settings"]["vote_seconds"])
            m["vote_deadline"] = room["deadline"]
            await self.emit(room, "voting.opened", {
                "matchup_id": m["matchup_id"],
                "prompt_text": m["prompt_text"],
                "answers": m["answers"],
                "eligible_voters": m["eligible"],
                "vote_deadline": room["deadline"],
                "index": game["matchup_index"],
                "count": len(game["matchups"]),
            })
        else:
            # Forfeit, void, or nobody to vote: no vote is held.
            room["phase"] = "TALLYING"
            await self._request_tally(room)

    async def _close_voting(self, room: dict) -> None:
        m = self.current_matchup(room)
        await self.emit(room, "voting.closed", {"matchup_id": m["matchup_id"]})
        room["phase"] = "TALLYING"
        # The marker goes out after a short grace, behind any vote still in flight.
        await self.schedule(room, "tally", self.settings.tally_grace_seconds)

    async def _request_tally(self, room: dict) -> None:
        game = room["game"]
        m = self.current_matchup(room)
        answered = [s for s in ("A", "B") if m["answers"][s]]
        marker = TallyRequested(
            matchup_id=m["matchup_id"], game_id=game["game_id"], round=game["round"],
            multiplier=game["multiplier"], prompt_id=m["prompt_id"],
            authors={"A": m["player_a"], "B": m["player_b"]},
            nicknames={"A": self.nickname(room, m["player_a"]), "B": self.nickname(room, m["player_b"])},
            status=m["status"] or "void",
            answered_slot=answered[0] if m["status"] == "forfeit" else None,
        )
        event = EventEnvelope.new("tally.requested", marker, producer=self.settings.service_name,
                                  room_code=room["room_code"], game_id=game["game_id"])
        await self.producer.send(Topics.VOTES_CAST, event, key=room["room_code"])
        self.voters.pop(m["matchup_id"], None)
        await self.schedule(room, "result_timeout", self.settings.result_timeout_seconds)

    async def _apply_result(self, room: dict, result: dict | None) -> None:
        """Store a matchup result (None = scoring never answered) and start the reveal."""
        game = room["game"]
        m = self.current_matchup(room)
        if result is None:
            log.warning("no result for %s; continuing with 0 points", m["matchup_id"])
            result = {"matchup_id": m["matchup_id"], "votes": {"A": 0, "B": 0}, "points": {"A": 0, "B": 0},
                      "authors": {"A": m["player_a"], "B": m["player_b"]}, "sweep": False, "status": "void"}
        m["result"] = result
        game.setdefault("history", []).append({
            "round": game["round"],
            "prompt_text": m["prompt_text"],
            "status": result.get("status", m["status"]),
            "answers": m["answers"],
            "authors": {"A": m["player_a"], "B": m["player_b"]},
            "nicknames": {"A": self.nickname(room, m["player_a"]), "B": self.nickname(room, m["player_b"])},
            "votes": result.get("votes", {"A": 0, "B": 0}),
            "points": result.get("points", {"A": 0, "B": 0}),
            "sweep": result.get("sweep", False),
        })
        for slot in ("A", "B"):
            author = result["authors"].get(slot)
            if author:
                game["standings"][author] = game["standings"].get(author, 0) + result["points"].get(slot, 0)
        room["phase"] = "MATCHUP_RESULT"
        await self.schedule(room, "reveal_end", room["settings"]["reveal_seconds"])
        await self.emit(room, "matchup.revealed", {"matchup_id": m["matchup_id"], "reveal_deadline": room["deadline"],
                                                    "standings": self.standings(room)})

    async def _game_over(self, room: dict) -> None:
        game = room["game"]
        standings = self.standings(room)
        top = standings[0]["score"] if standings else 0
        winners = [s["player_id"] for s in standings if s["score"] == top]
        room["phase"] = "GAME_OVER"
        ended = iso(now())
        summary = {
            "game_id": game["game_id"], "room_code": room["room_code"],
            "started_at": game["started_at"], "ended_at": ended,
            "length_s": round((parse_iso(ended) - parse_iso(game["started_at"])).total_seconds(), 1),
            "players": [{"id": p["id"], "nickname": p["nickname"], "is_ai": p.get("is_ai", False)} for p in room["players"]],
            "audience": len(room["audience"]),
            "standings": standings,
            "winner_id": winners[0] if len(winners) == 1 else None,
            "winner_ids": winners,
            "rounds": game["round"],
        }
        # The stored game keeps every prompt and answer; the event stays small.
        await self.store.save_game({**summary, "matchups": game.get("history", [])})
        await self.schedule(room, "room_expire", self.settings.room_expire_minutes * 60)
        await self.emit(room, "game.over", summary)

    # ------------------------------------------------------------------ Kafka input

    async def on_answer(self, event: EventEnvelope) -> None:
        p = event.payload
        try:
            async with self.locked(event.room_code or "") as room:
                if room["phase"] != "ANSWERING":
                    return
                m = next((x for x in room["game"]["matchups"] if x["matchup_id"] == p["matchup_id"]), None)
                if m is None:
                    return
                slot = "A" if m["player_a"] == p["player_id"] else "B" if m["player_b"] == p["player_id"] else None
                if slot is None or m["answers"][slot]:
                    return              # not an author, or first answer already kept
                m["answers"][slot] = p["text"]
                if all(x["answers"]["A"] and x["answers"]["B"] for x in room["game"]["matchups"]):
                    await self.cancel_phase_timer(room)
                    await self._close_answering(room)
                await self.store.save(room)
        except ApiError:
            return

    async def on_vote(self, event: EventEnvelope) -> None:
        p = event.payload
        try:
            async with self.locked(event.room_code or "") as room:
                m = self.current_matchup(room)
                if room["phase"] != "VOTING" or m is None or m["matchup_id"] != p["matchup_id"]:
                    return
                if p["voter_id"] not in m["eligible"]:
                    return
                voters = self.voters.setdefault(m["matchup_id"], set())
                voters.add(p["voter_id"])
                if len(voters) >= len(m["eligible"]):
                    await self.cancel_phase_timer(room)
                    await self._close_voting(room)
                    await self.store.save(room)
        except ApiError:
            return

    async def on_result(self, event: EventEnvelope) -> None:
        p = event.payload
        try:
            async with self.locked(event.room_code or "") as room:
                m = self.current_matchup(room)
                if room["phase"] != "TALLYING" or m is None or m["matchup_id"] != p["matchup_id"]:
                    return              # late or duplicate result
                await self.cancel_phase_timer(room)
                await self._apply_result(room, p)
                await self.store.save(room)
        except ApiError:
            return

    # ------------------------------------------------------------------ views

    def public_snapshot(self, room: dict) -> dict:
        game = room.get("game") or {}
        m = self.current_matchup(room) if game else None
        current = None
        if m and room["phase"] in ("VOTING", "TALLYING", "MATCHUP_RESULT"):
            current = {"matchup_id": m["matchup_id"], "prompt_text": m["prompt_text"],
                       "answers": m["answers"] if m["status"] == "scored" else None,
                       "index": game["matchup_index"], "count": len(game["matchups"])}
            if room["phase"] == "MATCHUP_RESULT":
                current["result"] = m["result"]
        return {
            "room_code": room["room_code"],
            "phase": room["phase"],
            "host_id": room["host_id"],
            "settings": room["settings"],
            "game_id": game.get("game_id"),
            "round": game.get("round", 0),
            "rounds": room["settings"]["rounds"],
            "multiplier": game.get("multiplier", 1),
            "players": [{"id": p["id"], "nickname": p["nickname"], "is_ai": p.get("is_ai", False),
                         "left": p.get("left", False)} for p in room["players"]],
            "audience_count": len(room["audience"]),
            "deadline": room.get("deadline"),
            "current_matchup": current,
            "standings": self.standings(room) if game else [],
            "room_seq": room["room_seq"],
        }

    def internal_snapshot(self, room: dict) -> dict:
        snap = self.public_snapshot(room)
        game = room.get("game") or {}
        snap["audience"] = room["audience"]
        snap["matchups"] = [
            {k: m.get(k) for k in ("matchup_id", "prompt_text", "player_a", "player_b", "eligible", "status")}
            | {"answered": {s: bool(m["answers"][s]) for s in ("A", "B")}}
            for m in game.get("matchups", [])
        ]
        return snap

    def my_prompts(self, room: dict, user_id: str) -> list[dict]:
        game = room.get("game")
        if not game or room["phase"] != "ANSWERING":
            return []
        out = []
        for m in game["matchups"]:
            for slot in ("A", "B"):
                if m[f"player_{slot.lower()}"] == user_id:
                    out.append({"matchup_id": m["matchup_id"], "prompt_text": m["prompt_text"],
                                "answered": bool(m["answers"][slot])})
        return out
