"""Thin async client for the weclapp REST API v2."""
import asyncio
import re

import httpx

_TENANT = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_RETRY = {429, 502, 503, 504}


class WeclappError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"weclapp error {status}: {message}")
        self.status = status


class WeclappClient:
    def __init__(self, tenant: str, token: str, http: httpx.AsyncClient | None = None,
                 retries: int = 3, backoff: float = 1.0):
        if not _TENANT.match(tenant or ""):
            raise ValueError("tenant must be the weclapp sub-domain (lowercase letters, digits, '-')")
        self._base = f"https://{tenant}.weclapp.com/webapp/api/v2"
        self._token = token
        self._http = http or httpx.AsyncClient(timeout=60)
        self._retries = retries
        self._backoff = backoff

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "***")[:500]

    async def request(self, method: str, path: str, params: dict | None = None, json: dict | None = None):
        url = self._base + path
        headers = {"AuthenticationToken": self._token, "Accept": "application/json"}
        resp = None
        for attempt in range(self._retries):
            try:
                resp = await self._http.request(method, url, params=params, json=json, headers=headers)
            except httpx.HTTPError as exc:
                raise WeclappError(0, self._scrub(f"request failed: {type(exc).__name__}")) from None
            if resp.status_code not in _RETRY or attempt == self._retries - 1:
                break
            await asyncio.sleep(self._backoff * 2**attempt)
        if resp.status_code >= 400:
            detail = resp.text
            try:
                body = resp.json()
                detail = body.get("detail") or body.get("title") or detail
            except ValueError:
                pass
            raise WeclappError(resp.status_code, self._scrub(str(detail)))
        try:
            return resp.json()
        except ValueError:
            return {"text": resp.text[:2000]}

    async def aclose(self) -> None:
        await self._http.aclose()
