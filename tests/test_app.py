import json

import httpx
import pytest
from starlette.testclient import TestClient

from weclapp_mcp.app import build_app, load_settings

VALID = {"tok-aaaaaaaa", "tok-bbbbbbbb"}


class Weclapp:
    """Stands in for the weclapp API: accepts VALID tokens, records every call."""

    def __init__(self, status_for_unknown=401, down=False, no_rights=False):
        self.calls = []
        self.unknown = status_for_unknown
        self.down = down
        self.no_rights = no_rights

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("AuthenticationToken")
        self.calls.append((request.url.path, token))
        if self.down:
            return httpx.Response(503, text="down")
        if self.no_rights:
            return httpx.Response(403, json={"detail": "no rights"})
        if token not in VALID:
            return httpx.Response(self.unknown, json={"detail": "invalid token"})
        return httpx.Response(200, json={"result": 3})


def make_app(weclapp=None, **kw):
    weclapp = weclapp or Weclapp()
    http = httpx.AsyncClient(transport=httpx.MockTransport(weclapp))
    app = build_app("acme", host="micfil.remote-native.com", write_enabled=False, http=http, **kw)
    return app, weclapp


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}
H = {"content-type": "application/json", "accept": "application/json, text/event-stream"}


def auth(token):
    return {**H, "authorization": f"Bearer {token}"}


def post(app, headers, body=INIT):
    with TestClient(app, base_url="http://localhost") as c:
        return c.post("/mcp", json=body, headers=headers)


def test_health_is_open():
    app, weclapp = make_app()
    with TestClient(app) as c:
        assert c.get("/healthz").status_code == 200
    assert weclapp.calls == []


@pytest.mark.parametrize(
    "hdr",
    [
        {},
        {"authorization": "Bearer "},
        {"authorization": "Basic tok-aaaaaaaa"},
        {"authorization": "Bearer short"},
        {"authorization": "Bearer tok aaaaaaaa"},
        {"authorization": "Bearer " + "x" * 300},
    ],
)
def test_malformed_credentials_are_rejected_without_calling_weclapp(hdr):
    app, weclapp = make_app()
    r = post(app, {**H, **hdr})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert weclapp.calls == []


def test_token_weclapp_does_not_accept_is_rejected():
    app, weclapp = make_app()
    assert post(app, auth("tok-unknown1")).status_code == 401
    assert weclapp.calls == [("/webapp/api/v2/party/count", "tok-unknown1")]


def test_token_without_rights_is_still_accepted():
    app, _ = make_app(Weclapp(no_rights=True))
    assert post(app, auth("tok-aaaaaaaa")).status_code == 200


def test_weclapp_outage_is_503_not_401():
    app, _ = make_app(Weclapp(down=True))
    assert post(app, auth("tok-aaaaaaaa")).status_code == 503


def test_valid_token_initializes():
    app, _ = make_app()
    r = post(app, auth("tok-aaaaaaaa"))
    assert r.status_code == 200
    assert "weclapp" in r.text


def test_validated_token_is_cached():
    app, weclapp = make_app()
    with TestClient(app, base_url="http://localhost") as c:
        for i in range(3):
            c.post("/mcp", json={**INIT, "id": i}, headers=auth("tok-aaaaaaaa"))
    assert len([x for x in weclapp.calls if x[1] == "tok-aaaaaaaa"]) == 2  # the check and the user lookup, once for three requests


def test_validation_attempts_are_rate_limited():
    app, weclapp = make_app(max_validations_per_minute=3)
    with TestClient(app, base_url="http://localhost") as c:
        codes = [c.post("/mcp", json=INIT, headers=auth(f"tok-bad-{i:04d}")).status_code for i in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    assert len(weclapp.calls) == 3


def test_each_user_calls_weclapp_with_their_own_token():
    app, weclapp = make_app()
    call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "weclapp_count", "arguments": {"entity": "party"}}}
    with TestClient(app, base_url="http://localhost") as c:
        for tok in ("tok-aaaaaaaa", "tok-bbbbbbbb", "tok-aaaaaaaa"):
            r = c.post("/mcp", headers=auth(tok), json=call)
            assert r.json()["result"]["isError"] is False
    # per new token a check and a user lookup, then one tool call per request, each with the caller's own token
    assert [t for _, t in weclapp.calls] == ["tok-aaaaaaaa"] * 3 + ["tok-bbbbbbbb"] * 3 + ["tok-aaaaaaaa"]


def test_other_paths_404():
    app, _ = make_app()
    with TestClient(app) as c:
        assert c.get("/admin", headers=auth("tok-aaaaaaaa")).status_code == 404


def test_end_to_end_tools_list_and_bad_entity():
    app, _ = make_app()
    with TestClient(app, base_url="http://localhost") as c:
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=auth("tok-aaaaaaaa"))
        names = {t["name"] for t in r.json()["result"]["tools"]}
        assert names == {
            "weclapp_entities",
            "weclapp_fields",
            "weclapp_list",
            "weclapp_get",
            "weclapp_count",
            "weclapp_action",
            "weclapp_file",
            "weclapp_history",
        }
        r = c.post(
            "/mcp",
            headers=auth("tok-aaaaaaaa"),
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "weclapp_list", "arguments": {"entity": "../x"}}},
        )
        assert r.json()["result"]["isError"] is True


def test_settings_require_tenant(monkeypatch):
    monkeypatch.delenv("WECLAPP_TENANT", raising=False)
    with pytest.raises(SystemExit):
        load_settings()


def test_settings_reject_bad_tenant(monkeypatch):
    monkeypatch.setenv("WECLAPP_TENANT", "evil.example.com/x")
    with pytest.raises(SystemExit):
        load_settings()


def test_settings_need_no_secrets_and_default_read_only(monkeypatch):
    for k in ("WECLAPP_TOKEN", "MCP_BEARER_TOKEN", "WECLAPP_WRITE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("WECLAPP_TENANT", "acme")
    s = load_settings()
    assert s.write_enabled is False and s.tenant == "acme"
    monkeypatch.setenv("WECLAPP_WRITE", "1")
    assert load_settings().write_enabled is True


def test_one_noisy_client_cannot_use_up_the_validation_budget_of_others():
    app, _ = make_app(max_validations_per_minute=3)
    noisy = TestClient(app, base_url="http://localhost", client=("203.0.113.9", 5000))
    other = TestClient(app, base_url="http://localhost", client=("198.51.100.7", 5000))
    with other:  # one lifespan is enough; the noisy client only needs to be rejected
        flood = [noisy.post("/mcp", json=INIT, headers=auth(f"tok-bad-{i:04d}")).status_code for i in range(5)]
        assert flood == [401, 401, 401, 429, 429]
        assert other.post("/mcp", json=INIT, headers=auth("tok-aaaaaaaa")).status_code == 200


def test_the_server_introduces_itself_as_weclapp_mcp():
    app, _ = make_app()
    info = post(app, auth("tok-aaaaaaaa")).json()["result"]["serverInfo"]
    assert info["name"] == "weclapp MCP"


def test_the_history_names_the_weclapp_user_behind_each_token():
    def weclapp(request: httpx.Request) -> httpx.Response:
        token = request.headers.get("AuthenticationToken")
        if token not in VALID:
            return httpx.Response(401, json={"detail": "invalid"})
        if request.url.path.endswith("/user/currentUser"):
            return httpx.Response(200, json={"id": "1", "username": "anna@micfil.com" if token == "tok-aaaaaaaa" else "ben@micfil.com"})
        return httpx.Response(200, json={"result": 3})

    app = build_app(
        "acme", host="micfil.remote-native.com", write_enabled=True, http=httpx.AsyncClient(transport=httpx.MockTransport(weclapp))
    )
    upd = {"entity": "party", "id": "7", "body": {"company": "Neu"}, "dry_run": False}
    with TestClient(app, base_url="http://localhost") as c:

        def tool(token, name, args):
            body = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": name, "arguments": args}}
            return json.loads(c.post("/mcp", headers=auth(token), json=body).json()["result"]["content"][0]["text"])

        tool("tok-aaaaaaaa", "weclapp_update", upd)
        tool("tok-bbbbbbbb", "weclapp_update", {**upd, "id": "8"})
        events = tool("tok-bbbbbbbb", "weclapp_history", {})["events"]
    assert [(e["user"], e["record_id"]) for e in events] == [("ben@micfil.com", "8"), ("anna@micfil.com", "7")]
    assert "tok-" not in json.dumps(events) and "Neu" not in json.dumps(events)


def test_history_database_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("WECLAPP_TENANT", "acme")
    assert load_settings().history_db == ":memory:"
    monkeypatch.setenv("WECLAPP_HISTORY_DB", "/data/history.db")
    assert load_settings().history_db == "/data/history.db"


def test_delete_mode_comes_from_the_environment_and_adds_the_delete_tool(monkeypatch):
    monkeypatch.setenv("WECLAPP_TENANT", "acme")
    assert load_settings().delete_enabled is False
    monkeypatch.setenv("WECLAPP_DELETE", "1")
    assert load_settings().delete_enabled is True

    def names(**kw):
        http = httpx.AsyncClient(transport=httpx.MockTransport(Weclapp()))
        app = build_app("acme", host="micfil.remote-native.com", http=http, **kw)
        with TestClient(app, base_url="http://localhost") as c:
            r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=auth("tok-aaaaaaaa"))
            return {t["name"] for t in r.json()["result"]["tools"]}

    assert "weclapp_delete" in names(write_enabled=True, delete_enabled=True)
    assert "weclapp_delete" not in names(write_enabled=True)


async def test_user_names_are_forgotten_with_the_token_cache():
    from weclapp_mcp.app import TokenCheck

    clock = [0.0]
    check = TokenCheck("acme", httpx.AsyncClient(transport=httpx.MockTransport(Weclapp())), 30, clock=lambda: clock[0])
    assert await check("tok-aaaaaaaa") == "ok"
    clock[0] += 10_000
    assert await check("tok-bbbbbbbb") == "ok"
    assert len(check._label) == 1
