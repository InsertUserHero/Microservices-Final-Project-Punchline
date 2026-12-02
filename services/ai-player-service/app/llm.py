"""LLMClient: one chat-completion call to an OpenAI-compatible API (Groq by default).

It never raises. Any problem (no key, timeout, HTTP error, rate limit, empty output) returns
None, and the caller falls back to a canned answer, so a game never waits on the LLM.

Tuned for Groq's free tier on openai/gpt-oss-20b (measured December 2026):
- reasoning_effort "low": at the default effort the model sometimes spends the whole token
  budget thinking and returns an empty answer. At "low" a reply takes about 0.3 s and about 50 tokens.
- a small max_completion_tokens (300): the free tier allows 8,000 tokens per minute. The requested maximum
  seems to count against that budget up front, so 600 per call ran out with about 12 calls in parallel.
- at most `concurrency` calls in flight, and one retry of a 429 when Groq asks for a short wait.
The free tier also allows 1,000 requests per day on this model (about 40 calls per full 8-player room).

Check a key from the command line (inside services/ai-player-service):
    python -m app.llm "The worst thing to hear from your dentist"
"""

import asyncio
import logging
import time

import httpx

log = logging.getLogger(__name__)


class LLMStats:
    def __init__(self):
        self.calls = 0
        self.failures = 0
        self.rate_limited = 0
        self.empty_replies = 0
        self.total_latency_ms = 0.0
        self.last_error: str | None = None

    def as_dict(self) -> dict:
        ok = self.calls - self.failures - self.empty_replies
        return {
            "calls": self.calls,
            "failures": self.failures,
            "empty_replies": self.empty_replies,
            "rate_limited": self.rate_limited,
            "avg_latency_ms": round(self.total_latency_ms / ok, 1) if ok else None,
            "last_error": self.last_error,
        }


def retry_after_seconds(resp: httpx.Response) -> float | None:
    try:
        return float(resp.headers.get("retry-after", ""))
    except ValueError:
        return None


class LLMClient:
    def __init__(self, api_key: str, model: str, base_url: str, *, timeout: float = 8.0,
                 max_tokens: int = 300, reasoning_effort: str = "low", concurrency: int = 4,
                 max_retry_wait: float = 3.0, transport: httpx.AsyncBaseTransport | None = None,
                 sleep=asyncio.sleep):
        self.model = model
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self.max_retry_wait = max_retry_wait
        self.enabled = bool(api_key)
        self.stats = LLMStats()
        self._sleep = sleep
        self._slots = asyncio.Semaphore(concurrency)
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            timeout=timeout,
            transport=transport,
        )

    async def complete(self, system: str, user: str) -> str | None:
        """The model's reply text, or None on any failure. An empty reply (the model used its
        whole budget reasoning) is retried once: a fresh sample almost always answers."""
        if not self.enabled:
            return None
        text = await self._complete_once(system, user)
        if text == "":
            text = await self._complete_once(system, user)
        if not text:
            return self._fail("empty reply twice") if text == "" else None
        return text

    async def _complete_once(self, system: str, user: str) -> str | None:
        """Reply text, "" for an empty reply, or None for a failure (already counted)."""
        self.stats.calls += 1
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_completion_tokens": self.max_tokens,
            "temperature": 1.0,
        }
        if self.reasoning_effort:          # set LLM_REASONING_EFFORT= (empty) for non-reasoning models
            body["reasoning_effort"] = self.reasoning_effort
        try:
            async with self._slots:
                started = time.perf_counter()
                resp = await self._client.post("/chat/completions", json=body)
                if resp.status_code == 429:
                    self.stats.rate_limited += 1
                    wait = retry_after_seconds(resp)
                    if wait is None or wait > self.max_retry_wait:
                        return self._fail(f"rate limited (retry-after {wait})")
                    await self._sleep(wait)
                    started = time.perf_counter()
                    resp = await self._client.post("/chat/completions", json=body)
            if resp.status_code >= 400:
                return self._fail(f"HTTP {resp.status_code}: {resp.text[:200]}")
            choice = resp.json()["choices"][0]
            text = (choice["message"].get("content") or "").strip()
            if not text:
                self.stats.empty_replies += 1
                log.info("LLM empty reply (finish_reason=%s)", choice.get("finish_reason"))
                return ""
        except httpx.TimeoutException:
            return self._fail("timeout")
        except Exception as exc:   # network error, unexpected response shape
            return self._fail(f"{type(exc).__name__}: {exc}")
        self.stats.total_latency_ms += (time.perf_counter() - started) * 1000
        return text

    def _fail(self, reason: str) -> None:
        self.stats.failures += 1
        self.stats.last_error = reason
        log.warning("LLM call failed: %s", reason)
        return None

    async def close(self) -> None:
        await self._client.aclose()


def from_settings(s) -> LLMClient:
    return LLMClient(s.llm_api_key, s.llm_model, s.llm_base_url, timeout=s.llm_timeout_seconds,
                     max_tokens=s.llm_max_tokens, reasoning_effort=s.llm_reasoning_effort,
                     concurrency=s.llm_concurrency)


if __name__ == "__main__":   # manual key check
    import sys

    from .agents import AnswerAgent
    from .config import Settings
    from .personas import PERSONAS

    async def main() -> None:
        s = Settings(_env_file=("../../.env", ".env"))   # the repo-root .env, run from the service folder
        llm = from_settings(s)
        agent = AnswerAgent(llm)
        prompt = " ".join(sys.argv[1:]) or "The worst thing to hear from your dentist"
        print(f"model: {s.llm_model}  key set: {llm.enabled}")
        results = await asyncio.gather(*[agent.answer(p, prompt, family_friendly=False) for p in PERSONAS.values()])
        for persona, (text, source) in zip(PERSONAS.values(), results):
            print(f"{persona.name:>12} [{source}]: {text}")
        print(llm.stats.as_dict())
        await llm.close()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
