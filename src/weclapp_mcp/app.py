"""ASGI app: every user brings their own weclapp token as the bearer token; /healthz is open, the rest is 404.

The token is checked once against weclapp (cached by hash for a few minutes), kept only for the duration of the
request and used for all weclapp calls of that request. Nothing is stored or logged.
"""

import hashlib
import os
import re
import sys
import time
from collections import deque
from dataclasses import dataclass

import httpx
from starlette.responses import PlainTextResponse

from .client import TENANT, UserClient, WeclappClient, WeclappError, current_token, current_user
from .history import History
from .server import build_server

_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=-]{8,200}$")
_CACHE_SECONDS = 300


@dataclass
class Settings:
    tenant: str
    write_enabled: bool
    host: str
    history_db: str
    delete_enabled: bool = False


def load_settings() -> Settings:
    env = os.environ
    tenant = env.get("WECLAPP_TENANT", "")
    if not TENANT.match(tenant):
        sys.exit("WECLAPP_TENANT must be the weclapp sub-domain (lowercase letters, digits, '-')")
    return Settings(
        tenant=tenant,
        write_enabled=env.get("WECLAPP_WRITE") == "1",
        host=env.get("PUBLIC_HOST", "localhost"),
        history_db=env.get("WECLAPP_HISTORY_DB", ":memory:"),
        delete_enabled=env.get("WECLAPP_DELETE") == "1",
    )


class TokenCheck:
    """Asks weclapp whether a token is accepted. Valid tokens are cached by hash; attempts are rate limited."""

    def __init__(self, tenant: str, http: httpx.AsyncClient, max_per_minute: int, clock=time.monotonic):
        self._tenant, self._http, self._max, self._clock = tenant, http, max_per_minute, clock
        self._valid: dict[str, float] = {}
        self._label: dict[str, str] = {}
        self._attempts: dict[str, deque[float]] = {}

    async def __call__(self, token: str, client: str = "?") -> str:
        """Returns 'ok', 'invalid', 'limited' or 'down'."""
        now = self._clock()
        key = hashlib.sha256(token.encode()).hexdigest()
        if self._valid.get(key, 0) > now:
            return "ok"
        attempts = self._attempts.setdefault(client, deque())
        while attempts and attempts[0] < now - 60:
            attempts.popleft()
        self._attempts = {k: q for k, q in self._attempts.items() if q or k == client}  # forget quiet addresses
        if len(attempts) >= self._max:
            return "limited"
        attempts.append(now)
        try:
            await WeclappClient(self._tenant, token, http=self._http, retries=1).request("GET", "/party/count")
        except WeclappError as exc:
            if exc.status == 401:
                return "invalid"
            if exc.status != 403:  # 403 = valid token that merely lacks rights on this entity
                return "down"
        self._valid = {k: t for k, t in self._valid.items() if t > now}
        self._label = {k: name for k, name in self._label.items() if k in self._valid}  # names leave with their tokens
        self._valid[key] = now + _CACHE_SECONDS
        self._label[key] = await self._who(token)
        return "ok"

    async def _who(self, token: str) -> str:
        """The weclapp user name behind a token, for the history. Best effort: a failure here never rejects the token."""
        try:
            me = await WeclappClient(self._tenant, token, http=self._http, retries=1).request("GET", "/user/currentUser")
            return str(me.get("username") or me.get("email") or me.get("id") or "unknown")[:80] if isinstance(me, dict) else "unknown"
        except WeclappError:
            return "unknown"

    def user_of(self, token: str) -> str:
        return self._label.get(hashlib.sha256(token.encode()).hexdigest(), "unknown")


_REJECT = {
    "invalid": (401, "unauthorized"),
    "limited": (429, "too many attempts"),
    "down": (503, "weclapp not reachable"),
}


def _bearer(headers) -> str | None:
    value = dict(headers).get(b"authorization", b"").decode("latin-1")
    if not value.startswith("Bearer "):
        return None
    token = value[7:]
    return token if _TOKEN.match(token) else None


def build_app(
    tenant: str,
    host: str,
    write_enabled: bool = False,
    http: httpx.AsyncClient | None = None,
    max_validations_per_minute: int = 30,
    history_db: str = ":memory:",
    delete_enabled: bool = False,
):
    http = http or httpx.AsyncClient(timeout=60)
    mcp = build_server(
        UserClient(tenant, http),
        write_enabled=write_enabled,
        allowed_hosts=[host, "localhost", "127.0.0.1", "testserver"],
        history=History(history_db),
        delete_enabled=delete_enabled,
    )
    inner = mcp.streamable_http_app()
    check = TokenCheck(tenant, http, max_validations_per_minute)

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await inner(scope, receive, send)
            return
        path = scope["path"]
        if path == "/healthz":
            await PlainTextResponse("ok")(scope, receive, send)
        elif path == "/mcp" or path.startswith("/mcp/"):
            token = _bearer(scope["headers"])
            verdict = await check(token, (scope.get("client") or ("?",))[0]) if token else "invalid"
            if verdict != "ok":
                status, text = _REJECT[verdict]
                headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
                await PlainTextResponse(text, status, headers)(scope, receive, send)
                return
            reset, reset_user = current_token.set(token), current_user.set(check.user_of(token or ""))
            try:
                await inner(scope, receive, send)
            finally:
                current_token.reset(reset)
                current_user.reset(reset_user)
        else:
            await PlainTextResponse("not found", 404)(scope, receive, send)

    return app


def main() -> None:
    import uvicorn

    s = load_settings()
    uvicorn.run(
        build_app(s.tenant, s.host, s.write_enabled, history_db=s.history_db, delete_enabled=s.delete_enabled),
        host="0.0.0.0",
        port=8000,
        lifespan="on",
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
