import json

import pytest

from weclapp_mcp.client import WeclappError, current_user
from weclapp_mcp.history import History
from weclapp_mcp.server import build_server


@pytest.fixture
def clock():
    class C:
        t = 1000.0

        def __call__(self):
            self.t += 1
            return self.t

    return C()


@pytest.fixture
def hist(clock):
    return History(":memory:", clock=clock)


def put(h, **kw):
    h.record(**{"user": "anna@micfil.com", "tool": "weclapp_update", "entity": "party", "status": "ok", **kw})


def test_default_view_shows_writes_and_every_error_but_hides_reads_and_dry_runs(hist):
    put(hist, tool="weclapp_list", kind="read")
    put(hist, tool="weclapp_create", kind="write", dry_run=True)
    put(hist, tool="weclapp_create", kind="write", status="error", error="no such field")
    put(hist, tool="weclapp_list", kind="read", status="error", error="unknown entity")
    put(hist, tool="weclapp_update", kind="write", record_id="7")
    rows = hist.query()
    assert [(r["tool"], r["status"]) for r in rows] == [("weclapp_update", "ok"), ("weclapp_list", "error"), ("weclapp_create", "error")]
    assert len(hist.query(include_reads=True)) == 4 and len(hist.query(include_dry_runs=True)) == 4
    assert len(hist.query(include_reads=True, include_dry_runs=True)) == 5


def test_filters_paging_and_only_errors(hist):
    put(hist, kind="write", entity="party", record_id="7")
    put(hist, kind="write", entity="salesOrder", record_id="9", user="ben@micfil.com")
    put(hist, kind="write", entity="party", record_id="7", status="error", error="x")
    assert [r["entity"] for r in hist.query(entity="salesOrder")] == ["salesOrder"]
    assert len(hist.query(record_id="7")) == 2 and [r["user"] for r in hist.query(user="ben@micfil.com")] == ["ben@micfil.com"]
    assert [r["status"] for r in hist.query(only_errors=True)] == ["error"]
    first = hist.query(limit=1)[0]
    assert [r["id"] for r in hist.query(before_id=first["id"])] == [first["id"] - 1, first["id"] - 2]


def test_detail_round_trips_and_the_log_is_pruned_to_a_cap(clock):
    h = History(":memory:", clock=clock, keep=5)
    for i in range(12):
        put(h, kind="write", detail={"fields": ["a"], "n": i})
    rows = h.query(limit=50)
    assert len(rows) == 5 and rows[0]["detail"]["n"] == 11 and rows[-1]["detail"]["n"] == 7


async def call(mcp, name, args):
    res = await mcp.call_tool(name, args)
    content = res[0] if isinstance(res, tuple) else res
    return json.loads(content[0].text)


class FakeClient:
    def __init__(self):
        self.fail = None

    async def request(self, method, path, params=None, json=None):
        if self.fail:
            raise self.fail
        return {"id": "55"} if method in ("POST", "PUT") else {"result": []}


@pytest.fixture
def served(hist):
    client = FakeClient()
    mcp = build_server(client, write_enabled=True, history=hist)
    reset = current_user.set("anna@micfil.com")
    yield mcp, client, hist
    current_user.reset(reset)


async def test_history_tool_exists_only_with_a_history():
    plain = {t.name for t in await build_server(FakeClient(), False).list_tools()}
    with_h = {t.name for t in await build_server(FakeClient(), False, history=History(":memory:")).list_tools()}
    assert "weclapp_history" not in plain and "weclapp_history" in with_h


async def test_a_real_create_is_logged_with_user_entity_new_id_and_field_names_but_no_values(served):
    mcp, _, hist = served
    await call(mcp, "weclapp_create", {"entity": "party", "body": {"lastName": "Geheim", "email": "x@kunde.de"}, "dry_run": False})
    row = hist.query()[0]
    assert (row["user"], row["tool"], row["entity"], row["record_id"], row["dry_run"]) == (
        "anna@micfil.com",
        "weclapp_create",
        "party",
        "55",
        0,
    )
    assert row["detail"] == {"fields": ["email", "lastName"]}
    assert "Geheim" not in str(row) and "kunde.de" not in str(row)


async def test_update_and_action_are_logged_with_the_record_id(served):
    mcp, _, hist = served
    await call(mcp, "weclapp_update", {"entity": "party", "id": "7", "body": {"company": "A"}, "dry_run": False})
    await call(mcp, "weclapp_action", {"entity": "salesOrder", "action": "createSalesInvoice", "id": "9", "dry_run": False})
    rows = hist.query()
    assert [(r["tool"], r["entity"], r["record_id"], r["detail"].get("action")) for r in rows] == [
        ("weclapp_action", "salesOrder", "9", "createSalesInvoice"),
        ("weclapp_update", "party", "7", None),
    ]


async def test_a_failed_call_is_logged_with_the_reason_and_still_raises(served):
    mcp, client, hist = served
    client.fail = WeclappError(400, "lastName is required")
    with pytest.raises(Exception, match="lastName is required"):
        await mcp.call_tool("weclapp_create", {"entity": "party", "body": {"company": "A"}, "dry_run": False})
    row = hist.query()[0]
    assert row["status"] == "error" and "lastName is required" in row["error"] and row["detail"]["http_status"] == 400


async def test_a_validation_error_such_as_an_unknown_entity_is_logged_too(served):
    mcp, _, hist = served
    with pytest.raises(Exception, match="party"):
        await mcp.call_tool("weclapp_create", {"entity": "lead", "body": {"lastName": "X"}})
    row = hist.query()[0]
    assert row["status"] == "error" and row["entity"] == "lead" and "party" in row["error"]


async def test_reads_log_filter_names_only_and_show_up_when_asked_for(served):
    mcp, _, hist = served
    await call(mcp, "weclapp_list", {"entity": "party", "filters": {"email-eq": "privat@kunde.de"}})
    await call(mcp, "weclapp_get", {"entity": "party", "id": "7"})
    assert hist.query() == []
    rows = hist.query(include_reads=True)
    assert rows[1]["detail"] == {"filters": ["email-eq"]} and rows[0]["record_id"] == "7" and "privat" not in str(rows)


async def test_the_history_tool_lists_the_log_and_is_not_logged_itself(served):
    mcp, _, hist = served
    await call(mcp, "weclapp_update", {"entity": "party", "id": "7", "body": {"company": "A"}, "dry_run": False})
    out = await call(mcp, "weclapp_history", {"limit": 5})
    assert out["events"][0]["record_id"] == "7" and "note" in out
    assert len(hist.query(include_reads=True, include_dry_runs=True)) == 1
    capped = await call(mcp, "weclapp_history", {"limit": 100000})
    assert capped["events"]


class BrokenHistory(History):
    def record(self, **kw):
        raise RuntimeError("disk full")


async def test_a_failing_history_never_turns_a_done_write_into_an_error_nor_hides_the_real_error():
    client = FakeClient()
    mcp = build_server(client, write_enabled=True, history=BrokenHistory(":memory:"))
    out = await call(mcp, "weclapp_create", {"entity": "party", "body": {"lastName": "X"}, "dry_run": False})
    assert out == {"id": "55"}
    client.fail = WeclappError(400, "lastName is required")
    with pytest.raises(Exception, match="lastName is required"):
        await mcp.call_tool("weclapp_create", {"entity": "party", "body": {}, "dry_run": False})
