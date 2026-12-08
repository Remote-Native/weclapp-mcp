import httpx
import pytest
from starlette.testclient import TestClient

from weclapp_mcp.app import build_app, load_settings


class FakeClient:
    async def request(self, *a, **k):
        return {"result": []}


@pytest.fixture
def app():
    return build_app(FakeClient(), bearer="good-token", host="micfil.remote-native.com", write_enabled=False)


INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}
H = {"content-type": "application/json", "accept": "application/json, text/event-stream"}


def test_health_is_open(app):
    with TestClient(app) as c:
        assert c.get("/healthz").status_code == 200


@pytest.mark.parametrize("hdr", [{}, {"authorization": "Bearer wrong"}, {"authorization": "Basic good-token"}, {"authorization": "Bearer "}])
def test_mcp_requires_exact_bearer(app, hdr):
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post("/mcp", json=INIT, headers={**H, **hdr})
        assert r.status_code == 401


def test_mcp_with_token_initializes(app):
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post("/mcp", json=INIT, headers={**H, "authorization": "Bearer good-token"})
        assert r.status_code == 200
        assert "weclapp" in r.text


def test_other_paths_404(app):
    with TestClient(app) as c:
        assert c.get("/admin", headers={"authorization": "Bearer good-token"}).status_code == 404


def test_settings_require_secrets(monkeypatch):
    for k in ("WECLAPP_TENANT", "WECLAPP_TOKEN", "MCP_BEARER_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit):
        load_settings()


def test_settings_reject_short_bearer(monkeypatch):
    monkeypatch.setenv("WECLAPP_TENANT", "acme")
    monkeypatch.setenv("WECLAPP_TOKEN", "t")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "short")
    with pytest.raises(SystemExit):
        load_settings()


def test_settings_ok_defaults_read_only(monkeypatch):
    monkeypatch.setenv("WECLAPP_TENANT", "acme")
    monkeypatch.setenv("WECLAPP_TOKEN", "t")
    monkeypatch.setenv("MCP_BEARER_TOKEN", "x" * 32)
    monkeypatch.delenv("WECLAPP_WRITE", raising=False)
    s = load_settings()
    assert s.write_enabled is False and s.tenant == "acme"
    monkeypatch.setenv("WECLAPP_WRITE", "1")
    assert load_settings().write_enabled is True


def test_end_to_end_tools_list_and_call_over_http(app):
    auth = {**H, "authorization": "Bearer good-token"}
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=auth)
        names = {t["name"] for t in r.json()["result"]["tools"]}
        assert names == {"weclapp_entities", "weclapp_fields", "weclapp_list", "weclapp_get", "weclapp_count"}
        r = c.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                   "params": {"name": "weclapp_count", "arguments": {"entity": "party"}}})
        assert "result" in r.text
        r = c.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                   "params": {"name": "weclapp_list", "arguments": {"entity": "../x"}}})
        assert r.json()["result"]["isError"] is True
