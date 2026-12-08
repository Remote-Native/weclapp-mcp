"""ASGI app: bearer auth in front of the MCP endpoint, open /healthz, everything else 404."""
import hmac
import os
import sys
from dataclasses import dataclass

from starlette.responses import PlainTextResponse

from .client import WeclappClient
from .server import build_server


@dataclass
class Settings:
    tenant: str
    token: str
    bearer: str
    write_enabled: bool
    host: str


def load_settings() -> Settings:
    env = os.environ
    missing = [k for k in ("WECLAPP_TENANT", "WECLAPP_TOKEN", "MCP_BEARER_TOKEN") if not env.get(k)]
    if missing:
        sys.exit(f"missing environment variables: {', '.join(missing)}")
    if len(env["MCP_BEARER_TOKEN"]) < 32:
        sys.exit("MCP_BEARER_TOKEN must be at least 32 characters")
    return Settings(
        tenant=env["WECLAPP_TENANT"],
        token=env["WECLAPP_TOKEN"],
        bearer=env["MCP_BEARER_TOKEN"],
        write_enabled=env.get("WECLAPP_WRITE") == "1",
        host=env.get("PUBLIC_HOST", "localhost"),
    )


def build_app(client, bearer: str, host: str, write_enabled: bool = False):
    mcp = build_server(client, write_enabled=write_enabled, allowed_hosts=[host, "localhost", "127.0.0.1", "testserver"])
    inner = mcp.streamable_http_app()
    expected = f"Bearer {bearer}".encode()

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await inner(scope, receive, send)
            return
        path = scope["path"]
        if path == "/healthz":
            await PlainTextResponse("ok")(scope, receive, send)
        elif path == "/mcp" or path.startswith("/mcp/"):
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, expected):
                await PlainTextResponse("unauthorized", 401, {"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
            await inner(scope, receive, send)
        else:
            await PlainTextResponse("not found", 404)(scope, receive, send)

    return app


def main() -> None:
    import uvicorn

    s = load_settings()
    client = WeclappClient(s.tenant, s.token)
    uvicorn.run(build_app(client, s.bearer, s.host, s.write_enabled), host="0.0.0.0", port=8000, lifespan="on",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
