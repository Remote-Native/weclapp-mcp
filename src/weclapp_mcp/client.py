"""Thin async client for the weclapp REST API v2."""

import asyncio
import re
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import unquote

import httpx

TENANT = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_RETRY = {429, 502, 503, 504}


def _safe_to_retry(method: str, status: int) -> bool:
    """A 429 means nothing was executed. After a gateway error a write may already have happened, so only reads retry."""
    return status == 429 or method.upper() == "GET"


@dataclass(frozen=True)
class RawResponse:
    """A file weclapp sent back (PDF, image, CSV ...), for requests made with raw=True."""

    content: bytes
    content_type: str
    filename: str | None


_FILENAME_EXT = re.compile(r"filename\*\s*=\s*([\w-]+)'[^']*'([^;]+)", re.IGNORECASE)  # RFC 5987: charset'lang'percent-encoded
_FILENAME = re.compile(r"""filename\s*=\s*"?([^";]+)"?""", re.IGNORECASE)


def _filename(disposition: str) -> str | None:
    """filename* wins over filename when both are given (RFC 6266)."""
    if ext := _FILENAME_EXT.search(disposition or ""):
        return unquote(ext.group(2).strip(), encoding=ext.group(1), errors="replace") or None
    match = _FILENAME.search(disposition or "")
    return match.group(1).strip() if match else None


class WeclappError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"weclapp error {status}: {message}")
        self.status = status


class WeclappClient:
    def __init__(self, tenant: str, token: str, http: httpx.AsyncClient | None = None, retries: int = 3, backoff: float = 1.0):
        if not TENANT.match(tenant or ""):
            raise ValueError("tenant must be the weclapp sub-domain (lowercase letters, digits, '-')")
        self._base = f"https://{tenant}.weclapp.com/webapp/api/v2"
        self._token = token
        self._http = http or httpx.AsyncClient(timeout=60)
        self._retries = retries
        self._backoff = backoff

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "***")[:500]

    async def request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json: dict | None = None,
        *,
        raw: bool = False,
        content: bytes | None = None,
        content_type: str | None = None,
        files: dict | None = None,
    ):
        """raw=True returns the response as a RawResponse (for file downloads). content/content_type send bytes as the
        request body, files sends a multipart form."""
        url = self._base + path
        headers = {"AuthenticationToken": self._token, "Accept": "*/*" if raw else "application/json"}
        if content is not None:
            headers["Content-Type"] = content_type or "application/octet-stream"
        resp: httpx.Response | None = None
        for attempt in range(self._retries):
            try:
                resp = await self._http.request(method, url, params=params, json=json, content=content, files=files, headers=headers)
            except httpx.HTTPError as exc:
                raise WeclappError(0, self._scrub(f"request failed: {type(exc).__name__}")) from None
            if resp.status_code not in _RETRY or attempt == self._retries - 1 or not _safe_to_retry(method, resp.status_code):
                break
            await asyncio.sleep(self._backoff * 2**attempt)
        assert resp is not None
        if resp.status_code >= 400:
            detail = resp.text
            try:
                body = resp.json()
                detail = body.get("detail") or body.get("title") or detail
            except ValueError:
                pass
            raise WeclappError(resp.status_code, self._scrub(str(detail)))
        if raw:
            ctype = resp.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
            return RawResponse(resp.content, ctype, _filename(resp.headers.get("content-disposition", "")))
        try:
            return resp.json()
        except ValueError:
            return {"text": resp.text[:2000]}

    async def aclose(self) -> None:
        await self._http.aclose()


# The caller's own weclapp token for the request being served; set by the ASGI layer.
current_token: ContextVar[str | None] = ContextVar("weclapp_token", default=None)
# Who that is (weclapp user name), for the history only; set next to the token.
current_user: ContextVar[str | None] = ContextVar("weclapp_user", default=None)


class UserClient:
    """Calls weclapp with the token of whoever is making the current request (nothing is stored)."""

    def __init__(self, tenant: str, http: httpx.AsyncClient | None = None, retries: int = 3, backoff: float = 1.0):
        self._tenant = tenant
        self._http = http or httpx.AsyncClient(timeout=60)
        self._retries = retries
        self._backoff = backoff

    async def request(self, method: str, path: str, params: dict | None = None, json: dict | None = None, **extra):
        token = current_token.get()
        if not token:
            raise WeclappError(401, "no weclapp token on this request")
        client = WeclappClient(self._tenant, token, http=self._http, retries=self._retries, backoff=self._backoff)
        return await client.request(method, path, params=params, json=json, **extra)

    async def aclose(self) -> None:
        await self._http.aclose()
