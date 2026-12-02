"""ServiceClient: calls another service's /internal/... routes with this service's token."""

import logging
from typing import Any

import httpx

from .errors import ApiError

log = logging.getLogger(__name__)


class ServiceClient:
    def __init__(self, base_url: str, token: str, *, name: str, timeout: float = 3.0):
        self.name = name
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=timeout,
        )

    async def request(self, method: str, path: str, **kwargs) -> Any:
        try:
            resp = await self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            log.warning("%s %s %s failed: %s", self.name, method, path, exc)
            raise ApiError(502, "UPSTREAM_UNAVAILABLE", f"{self.name} is not reachable.") from exc
        if resp.status_code >= 400:
            log.warning("%s %s %s -> %s %s", self.name, method, path, resp.status_code, resp.text[:200])
            raise ApiError(502, "UPSTREAM_ERROR", f"{self.name} returned {resp.status_code}.")
        return resp.json() if resp.content else None

    async def get(self, path: str, **kwargs) -> Any:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs) -> Any:
        return await self.request("POST", path, **kwargs)

    async def delete(self, path: str, **kwargs) -> Any:
        return await self.request("DELETE", path, **kwargs)

    async def close(self) -> None:
        await self._client.aclose()
