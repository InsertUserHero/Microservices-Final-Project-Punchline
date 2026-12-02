"""AnswerAgent writes an AI player's answer with the LLM; RandomVoter picks its votes.

Votes are random on purpose: the LLM never sees text other players typed, so there is no
prompt-injection path, and AI votes add noise but no taste of their own to who wins.
The only inputs to the LLM are the prompt (from the admin-curated prompt library) and the
bot's own persona."""

import random
import re

from .llm import LLMClient
from .personas import Persona

MAX_ANSWER = 80   # input-service rejects longer answers


TYPOGRAPHY = str.maketrans({"‑": "-", "‐": "-", "‘": "'", "’": "'"})


def clean_answer(text: str) -> str:
    """One line, no wrapping quotes or "Answer:" label, at most 80 characters (cut at a word boundary)."""
    text = " ".join(str(text).translate(TYPOGRAPHY).split())
    text = re.sub(r"^(answer|response)\s*:\s*", "", text, flags=re.I)
    text = text.strip().strip('"“”\'`').strip()
    if len(text) > MAX_ANSWER:
        cut = text[:MAX_ANSWER]
        space = cut.rfind(" ")
        text = (cut[:space] if space > MAX_ANSWER // 2 else cut).rstrip(" ,;:-")
    return text


class AnswerAgent:
    def __init__(self, llm: LLMClient, rng: random.Random | None = None):
        self.llm = llm
        self.rng = rng or random.Random()
        self.llm_answers = 0
        self.canned_answers = 0

    @staticmethod
    def build_messages(persona: Persona, prompt_text: str, family_friendly: bool) -> tuple[str, str]:
        system = (
            f"You are {persona.name}, a player in a party game where players write funny answers "
            f"to prompts and the room votes for the funniest. Your comedy style: {persona.style}\n"
            "Write ONE short, punchy answer to the prompt. At most 80 characters, no hashtags, "
            "no emoji, do not repeat the prompt.\n"
            + ("Keep it family friendly: no profanity, sex, drugs or gore.\n" if family_friendly
               else "Keep it suitable for a college classroom: no slurs or hateful content.\n")
            + "Reply with only the answer text: no quotes, no explanation."
        )
        user = f"<prompt>{prompt_text}</prompt>"
        return system, user

    async def answer(self, persona: Persona, prompt_text: str, family_friendly: bool) -> tuple[str, str]:
        """Return (answer, source), where source is "llm" or "canned"."""
        system, user = self.build_messages(persona, prompt_text, family_friendly)
        reply = await self.llm.complete(system, user)
        if reply is not None:
            text = clean_answer(reply)
            if text and not re.fullmatch(r"\W*", text):
                self.llm_answers += 1
                return text, "llm"
        self.canned_answers += 1
        return self.rng.choice(persona.canned), "canned"


class RandomVoter:
    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.votes = 0

    def vote(self) -> str:
        self.votes += 1
        return self.rng.choice(("A", "B"))
