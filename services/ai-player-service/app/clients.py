"""HTTP clients: auth-service (mint a bot's player token) and input-service (submit as the bot)."""

import asyncio
import logging

import httpx

from punchline_common.http import ServiceClient

log = logging.getLogger(__name__)

# input-service learns about a round from the same game.events message this service reacts to,
# so a very fast bot can arrive before input-service has caught up: retry those answers briefly.
RETRY_STATUSES = {403, 404, 502, 503}


class AuthClient:
    def __init__(self, base_url: str, service_token: str):
        self._client = ServiceClient(base_url, service_token, name="auth-service", timeout=5)

    async def ai_token(self, nickname: str, persona: str) -> dict:
        """{access_token, user_id, expires_in} for a new AI player."""
        return await self._client.post("/internal/auth/ai-token", json={"nickname": nickname, "persona": persona})

    async def close(self) -> None:
        await self._client.close()


class InputClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 attempts: int = 3, backoff: float = 1.0):
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=5, transport=transport)
        self.attempts = attempts
        self.backoff = backoff

    async def _post(self, path: str, token: str, body: dict) -> int:
        status = 0
        for attempt in range(1, self.attempts + 1):
            try:
                resp = await self._client.post(path, json=body, headers={"Authorization": f"Bearer {token}"})
                status = resp.status_code
                if status not in RETRY_STATUSES:
                    if status >= 400:
                        log.info("input-service %s -> %s %s", path, status, resp.text[:200])
                    return status
            except httpx.HTTPError as exc:
                log.warning("input-service %s failed: %s", path, exc)
            if attempt < self.attempts:
                await asyncio.sleep(self.backoff * attempt)
        return status

    async def submit_answer(self, token: str, room_code: str, matchup_id: str, text: str) -> int:
        return await self._post("/api/input/answers", token,
                                {"room_code": room_code, "matchup_id": matchup_id, "text": text})

    async def cast_vote(self, token: str, room_code: str, matchup_id: str, slot: str) -> int:
        return await self._post("/api/input/votes", token,
                                {"room_code": room_code, "matchup_id": matchup_id, "answer_slot": slot})

    async def close(self) -> None:
        await self._client.aclose()
