import json

import pytest

from weclapp_mcp.server import build_server

TOKEN = "tok"


class FakeClient:
    def __init__(self):
        self.calls = []
        self.response = {"result": [{"id": "1"}]}

    async def request(self, method, path, params=None, json=None):
        self.calls.append((method, path, params, json))
        return self.response


async def call(mcp, name, args):
    res = await mcp.call_tool(name, args)
    content = res[0] if isinstance(res, tuple) else res
    return json.loads(content[0].text)


def names(mcp):
    import asyncio

    return {t.name for t in asyncio.get_event_loop().run_until_complete(mcp.list_tools())} if False else None


async def tool_names(mcp):
    return {t.name for t in await mcp.list_tools()}


async def test_read_only_by_default_has_no_write_or_delete_tools():
    mcp = build_server(FakeClient(), write_enabled=False)
    n = await tool_names(mcp)
    assert n == {"weclapp_entities", "weclapp_fields", "weclapp_list", "weclapp_get", "weclapp_count", "weclapp_action"}


async def test_write_tools_only_when_enabled_and_never_delete():
    n = await tool_names(build_server(FakeClient(), write_enabled=True))
    assert {"weclapp_create", "weclapp_update"} <= n
    assert not any("delete" in x for x in n)


async def test_entities_lists_entities():
    out = await call(build_server(FakeClient(), False), "weclapp_entities", {})
    assert "party" in out["entities"] and "salesOrder" in out["entities"]


async def test_fields_for_entity():
    out = await call(build_server(FakeClient(), False), "weclapp_fields", {"entity": "party"})
    assert "company" in out["fields"]


async def test_list_builds_request():
    c = FakeClient()
    await call(
        build_server(c, False),
        "weclapp_list",
        {
            "entity": "party",
            "filters": {"customerNumber-notnull": ""},
            "sort": "-lastModifiedDate",
            "page": 2,
            "page_size": 10,
            "properties": "id,company",
        },
    )
    method, path, params, _ = c.calls[0]
    assert (method, path) == ("GET", "/party")
    assert params["pageSize"] == 10 and params["page"] == 2
    assert params["sort"] == "-lastModifiedDate" and params["properties"] == "id,company"
    assert params["customerNumber-notnull"] == ""


async def test_list_rejects_unknown_entity():
    with pytest.raises(Exception, match="entity"):
        await build_server(FakeClient(), False).call_tool("weclapp_list", {"entity": "../admin"})


async def test_get_and_count():
    c = FakeClient()
    mcp = build_server(c, False)
    await call(mcp, "weclapp_get", {"entity": "party", "id": "42"})
    await call(mcp, "weclapp_count", {"entity": "party", "filters": {"company-ilike": "%a%"}})
    assert c.calls[0][:2] == ("GET", "/party/id/42")
    assert c.calls[1][:2] == ("GET", "/party/count")
    assert c.calls[1][2]["company-ilike"] == "%a%"


async def test_create_defaults_to_dry_run():
    c = FakeClient()
    await call(build_server(c, True), "weclapp_create", {"entity": "party", "body": {"company": "A"}})
    method, path, params, body = c.calls[0]
    assert (method, path) == ("POST", "/party") and params == {"dryRun": "true"} and body == {"company": "A"}


async def test_create_real_only_when_dry_run_false():
    c = FakeClient()
    await call(build_server(c, True), "weclapp_create", {"entity": "party", "body": {"company": "A"}, "dry_run": False})
    assert c.calls[0][2] in (None, {})


async def test_update_uses_put_partial_and_dry_run_default():
    c = FakeClient()
    await call(build_server(c, True), "weclapp_update", {"entity": "party", "id": "7", "body": {"company": "B"}})
    method, path, params, _ = c.calls[0]
    assert (method, path) == ("PUT", "/party/id/7")
    assert params["ignoreMissingProperties"] == "true" and params["dryRun"] == "true"


async def test_output_is_capped():
    c = FakeClient()
    c.response = {"result": ["x" * 1000] * 500}
    out = await call(build_server(c, False, max_chars=2000), "weclapp_list", {"entity": "party"})
    assert out["truncated"] is True and len(json.dumps(out)) < 4000


async def test_action_tool_always_registered_but_post_needs_write():
    n = await tool_names(build_server(FakeClient(), write_enabled=False))
    assert "weclapp_action" in n


async def test_get_action_runs_without_write_mode():
    c = FakeClient()
    await call(build_server(c, False), "weclapp_action", {"entity": "user", "action": "currentUser"})
    assert c.calls == [("GET", "/user/currentUser", None, None)]


async def test_post_action_refused_in_read_only_mode():
    c = FakeClient()
    with pytest.raises(Exception, match="write"):
        await build_server(c, False).call_tool(
            "weclapp_action", {"entity": "salesOrder", "action": "createSalesInvoice", "id": "1", "dry_run": False}
        )
    assert c.calls == []


async def test_post_action_defaults_to_local_preview():
    c = FakeClient()
    out = await call(build_server(c, True), "weclapp_action", {"entity": "salesOrder", "action": "createSalesInvoice", "id": "5"})
    assert c.calls == [] and out["dry_run"] is True and out["would_call"] == "POST /salesOrder/id/5/createSalesInvoice"


async def test_post_action_executes_with_dry_run_false():
    c = FakeClient()
    await call(
        build_server(c, True), "weclapp_action", {"entity": "quotation", "action": "accept", "id": "9", "body": {"a": 1}, "dry_run": False}
    )
    assert c.calls == [("POST", "/quotation/id/9/accept", None, {"a": 1})]


async def test_action_scope_is_enforced():
    c = FakeClient()
    with pytest.raises(Exception, match="id"):
        await build_server(c, True).call_tool("weclapp_action", {"entity": "salesOrder", "action": "createSalesInvoice", "dry_run": False})
    with pytest.raises(Exception, match="no id"):
        await build_server(c, False).call_tool("weclapp_action", {"entity": "user", "action": "currentUser", "id": "1"})
    assert c.calls == []


async def test_entities_lists_actions():
    out = await call(build_server(FakeClient(), False), "weclapp_entities", {})
    assert "createSalesInvoice" in out["actions"]["salesOrder"] and "softDelete" not in out["actions"].get("user", [])


async def test_list_and_get_pass_referenced_entities_and_additional_properties():
    c = FakeClient()
    mcp = build_server(c, False)
    await call(mcp, "weclapp_list", {"entity": "salesOrder", "include_referenced": True, "additional_properties": "currentSalesStage"})
    await call(mcp, "weclapp_get", {"entity": "salesOrder", "id": "3", "include_referenced": True})
    assert c.calls[0][2]["includeReferencedEntities"] == "true" and c.calls[0][2]["additionalProperties"] == "currentSalesStage"
    assert c.calls[1][2] == {"includeReferencedEntities": "true"}
