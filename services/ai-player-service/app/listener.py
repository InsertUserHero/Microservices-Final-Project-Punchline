"""GameEventListener: turns game.events into AI answers and votes.

Each action runs as its own task, so the Kafka consumer never waits on the LLM or on the
human-like pause before acting. Events whose deadline has already passed (a replay after a
restart, or a slow consumer) are skipped."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from punchline_common.events import EventEnvelope

from .agents import AnswerAgent, RandomVoter
from .config import Settings
from .registry import AIPlayerRegistry, Bot

log = logging.getLogger(__name__)


def to_ts(value: str | None) -> float:
    if not value:
        return 0.0
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


class GameEventListener:
    def __init__(self, registry: AIPlayerRegistry, answers: AnswerAgent, voter: RandomVoter, input_client,
                 settings: Settings, *, rng: random.Random | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 clock: Callable[[], float] = time.time):
        self.registry = registry
        self.answers = answers
        self.voter = voter
        self.input = input_client
        self.settings = settings
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.clock = clock
        self.family_friendly: dict[str, bool] = {}
        self.tasks: set[asyncio.Task] = set()
        self.submitted = {"answers": 0, "votes": 0, "rejected": 0, "skipped_late": 0}

    # ------------------------------------------------------------------ dispatch

    HANDLED = ("room.created", "room.settings_changed", "game.started", "prompts.assigned",
               "voting.opened", "player.left", "room.closed")

    async def on_event(self, event: EventEnvelope) -> None:
        code = (event.room_code or "").upper()
        p = event.payload
        t = event.event_type
        if t in ("room.created", "room.settings_changed", "game.started"):
            settings = p.get("settings") or {}
            if "family_friendly" in settings:
                self.family_friendly[code] = bool(settings["family_friendly"])
            return
        if t == "player.left":
            await self.registry.remove(p.get("player_id", ""))
            return
        if t == "room.closed":
            await self.registry.remove_room(code)
            self.family_friendly.pop(code, None)
            return

        bots = {b.player_id: b for b in self.registry.bots_in(code)}
        if not bots:
            return
        if t == "prompts.assigned":
            deadline = to_ts(p.get("answer_deadline"))
            if self._too_late(deadline):
                return
            for m in p.get("matchups", []):
                for author in (m.get("player_a"), m.get("player_b")):
                    if author in bots:
                        self._spawn(self._answer(bots[author], code, m, deadline))
        elif t == "voting.opened":
            deadline = to_ts(p.get("vote_deadline"))
            if self._too_late(deadline):
                return
            for voter_id in p.get("eligible_voters", []):
                if voter_id in bots:
                    self._spawn(self._vote(bots[voter_id], code, p["matchup_id"], deadline))

    # ------------------------------------------------------------------ actions

    async def _answer(self, bot: Bot, code: str, matchup: dict, deadline: float) -> None:
        started = self.clock()
        text, source = await self.answers.answer(
            bot.persona_obj, matchup.get("prompt_text", ""), self.family_friendly.get(code, False))
        # Pause like a human would, counting the time the LLM already took.
        wanted = self.rng.uniform(self.settings.answer_delay_min, self.settings.answer_delay_max)
        await self._pause(wanted - (self.clock() - started), deadline)
        status = await self.input.submit_answer(bot.token, code, matchup["matchup_id"], text)
        self._count(status, "answers")
        log.info("AI %s answered %s (%s) -> %s", bot.nickname, matchup["matchup_id"], source, status)

    async def _vote(self, bot: Bot, code: str, matchup_id: str, deadline: float) -> None:
        wanted = self.rng.uniform(self.settings.vote_delay_min, self.settings.vote_delay_max)
        await self._pause(wanted, deadline)
        status = await self.input.cast_vote(bot.token, code, matchup_id, self.voter.vote())
        self._count(status, "votes")

    # ------------------------------------------------------------------ helpers

    def _too_late(self, deadline: float) -> bool:
        if deadline and self.clock() > deadline - self.settings.deadline_margin:
            self.submitted["skipped_late"] += 1
            return True
        return False

    async def _pause(self, seconds: float, deadline: float) -> None:
        if deadline:
            seconds = min(seconds, deadline - self.settings.deadline_margin - self.clock())
        if seconds > 0:
            await self.sleep(seconds)

    def _count(self, status: int, kind: str) -> None:
        if status == 202:
            self.submitted[kind] += 1
        else:
            self.submitted["rejected"] += 1

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("AI action failed", exc_info=task.exception())

    async def drain(self) -> None:
        """Wait for every pending action (tests)."""
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)
