import json

import pytest

from weclapp_mcp.server import build_server

TOKEN = "tok"


class FakeClient:
    def __init__(self):
        self.calls = []
        self.response = {"result": [{"id": "1"}]}
        self.extra = {}

    async def request(self, method, path, params=None, json=None, **extra):
        self.calls.append((method, path, params, json))
        self.extra = extra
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
    assert n == {"weclapp_entities", "weclapp_fields", "weclapp_list", "weclapp_get", "weclapp_count", "weclapp_action", "weclapp_file"}


async def test_write_tools_only_when_enabled_and_no_delete_by_default():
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


# --- delete (off by default) and files ---------------------------------------------------------
import base64  # noqa: E402

from weclapp_mcp.client import RawResponse  # noqa: E402


def blocks_of(res):
    return res[0] if isinstance(res, tuple) else res


def srv(client, write=True, delete=False, **kw):
    return build_server(client, write_enabled=write, delete_enabled=delete, **kw)


async def test_delete_tool_needs_write_and_delete_mode():
    assert "weclapp_delete" not in await tool_names(srv(FakeClient(), write=True, delete=False))
    assert "weclapp_delete" not in await tool_names(srv(FakeClient(), write=False, delete=True))
    assert "weclapp_delete" in await tool_names(srv(FakeClient(), write=True, delete=True))


async def test_delete_previews_the_record_and_validates_with_dry_run_by_default():
    c = FakeClient()
    c.response = {"id": "7", "company": "Acme", "lastModifiedDate": 1, "addresses": [{"city": "X"}]}
    out = await call(srv(c, delete=True), "weclapp_delete", {"entity": "party", "id": "7"})
    assert [(m, p) for m, p, *_ in c.calls] == [("GET", "/party/id/7"), ("DELETE", "/party/id/7")]
    assert c.calls[1][2] == {"dryRun": "true"}
    assert out["dry_run"] is True and out["would_delete"] == {"id": "7", "company": "Acme", "lastModifiedDate": 1}


async def test_delete_really_deletes_only_with_dry_run_false():
    c = FakeClient()
    c.response = {"text": ""}
    out = await call(srv(c, delete=True), "weclapp_delete", {"entity": "party", "id": "7", "dry_run": False})
    assert c.calls == [("DELETE", "/party/id/7", None, None)] and out == {"deleted": True, "entity": "party", "id": "7"}


async def test_delete_refuses_entities_that_cannot_be_deleted():
    import weclapp_mcp.validation as v

    nodel = next(n for n, e in v.entities().items() if e["list"] and not e.get("delete"))
    c = FakeClient()
    with pytest.raises(Exception, match="delete"):
        await srv(c, delete=True).call_tool("weclapp_delete", {"entity": nodel, "id": "1", "dry_run": False})
    assert c.calls == []


async def test_deleting_actions_are_refused_unless_delete_mode_is_on():
    c = FakeClient()
    args = {"entity": "user", "action": "softDelete", "id": "3", "dry_run": False}
    with pytest.raises(Exception, match="delet"):
        await srv(c, delete=False).call_tool("weclapp_action", args)
    assert c.calls == []
    await call(srv(c, delete=True), "weclapp_action", args)
    assert c.calls == [("POST", "/user/id/3/softDelete", None, None)]


async def test_entities_lists_files_and_only_shows_deleting_actions_in_delete_mode():
    off = await call(srv(FakeClient(), delete=False), "weclapp_entities", {})
    on = await call(srv(FakeClient(), delete=True), "weclapp_entities", {})
    assert "downloadLatestQuotationPdf" in off["files"]["quotation"] and "uploadArticleImage" in off["files"]["article"]
    assert "softDelete" not in off["actions"]["user"] and "softDelete" in on["actions"]["user"]
    assert "party" in on["deletable"] and "deletable" not in off


def pdf(size=4):
    return RawResponse(b"%PDF"[:size] + b"x" * max(0, size - 4), "application/pdf", "Angebot 1.pdf")


async def test_download_returns_a_description_and_the_file_as_an_embedded_resource():
    c = FakeClient()
    c.response = pdf()
    res = await srv(c, write=False).call_tool("weclapp_file", {"entity": "quotation", "action": "downloadLatestQuotationPdf", "id": "5"})
    blocks = blocks_of(res)
    assert c.calls[0][:2] == ("GET", "/quotation/id/5/downloadLatestQuotationPdf") and c.extra == {"raw": True}
    meta = json.loads(blocks[0].text)
    assert meta == {"filename": "Angebot 1.pdf", "content_type": "application/pdf", "bytes": 4}
    assert blocks[1].resource.mimeType == "application/pdf" and base64.b64decode(blocks[1].resource.blob) == b"%PDFx"[:4]


async def test_an_image_comes_back_as_an_image_and_a_big_file_only_as_a_description():
    c = FakeClient()
    c.response = RawResponse(b"\x89PNG....", "image/png", "foto.png")
    blocks = blocks_of(await srv(c, write=False).call_tool("weclapp_file", {"entity": "party", "action": "downloadImage", "id": "1"}))
    assert blocks[1].type == "image" and blocks[1].mimeType == "image/png"
    c.response = pdf(5000)
    big = await srv(c, write=False, max_file_bytes=1000).call_tool(
        "weclapp_file", {"entity": "party", "action": "downloadImage", "id": "1"}
    )
    blocks = blocks_of(big)
    assert len(blocks) == 1 and "too large" in json.loads(blocks[0].text)["note"]


async def test_creating_a_file_needs_write_mode_and_previews_first():
    c = FakeClient()
    args = {"entity": "quotation", "action": "createQuotationPdf", "id": "5"}
    with pytest.raises(Exception, match="write"):
        await srv(c, write=False).call_tool("weclapp_file", args)
    out = await call(srv(c), "weclapp_file", args)
    assert c.calls == [] and out["dry_run"] is True and out["would_call"] == "POST /quotation/id/5/createQuotationPdf"
    c.response = pdf()
    await srv(c).call_tool("weclapp_file", {**args, "body": {"a": 1}, "dry_run": False})
    assert c.calls == [("POST", "/quotation/id/5/createQuotationPdf", None, {"a": 1})] and c.extra == {"raw": True}


async def test_upload_previews_with_size_and_hash_then_sends_the_bytes_with_their_type():
    c = FakeClient()
    data = base64.b64encode(b"hello").decode()
    args = {
        "entity": "article",
        "action": "uploadArticleImage",
        "id": "9",
        "params": {"name": "bild.png"},
        "file_base64": data,
        "filename": "bild.png",
    }
    out = await call(srv(c), "weclapp_file", args)
    assert c.calls == [] and out["file"] == {
        "filename": "bild.png",
        "content_type": "image/png",
        "bytes": 5,
        "sha256": out["file"]["sha256"],
    }
    await call(srv(c), "weclapp_file", {**args, "dry_run": False})
    assert c.calls == [("POST", "/article/id/9/uploadArticleImage", {"name": "bild.png"}, None)]
    assert c.extra == {"content": b"hello", "content_type": "image/png"}


@pytest.mark.parametrize(
    "extra,match",
    [({}, "file_base64"), ({"file_base64": "###"}, "base64"), ({"file_base64": base64.b64encode(b"x" * 20).decode()}, "larger")],
)
async def test_upload_needs_a_valid_file_within_the_size_cap(extra, match):
    c = FakeClient()
    args = {"entity": "article", "action": "uploadArticleImage", "id": "9", "params": {"name": "n"}, "dry_run": False, **extra}
    with pytest.raises(Exception, match=match):
        await srv(c, max_file_bytes=10).call_tool("weclapp_file", args)
    assert c.calls == []


async def test_multipart_upload_sends_the_file_as_a_form_part():
    c = FakeClient()
    args = {
        "entity": "purchaseInvoice",
        "action": "startInvoiceDocumentProcessing/multipartUpload",
        "file_base64": base64.b64encode(b"<xml/>").decode(),
        "filename": "rechnung.xml",
        "dry_run": False,
    }
    await call(srv(c), "weclapp_file", args)
    assert c.calls[0][:2] == ("POST", "/purchaseInvoice/startInvoiceDocumentProcessing/multipartUpload")
    assert c.extra == {"files": {"filename": ("rechnung.xml", b"<xml/>", "application/xml")}}


async def test_json_actions_and_file_actions_point_to_each_other():
    c = FakeClient()
    with pytest.raises(Exception, match="weclapp_file"):
        await srv(c).call_tool("weclapp_action", {"entity": "quotation", "action": "createQuotationPdf", "id": "1"})
    with pytest.raises(Exception, match="weclapp_action"):
        await srv(c).call_tool("weclapp_file", {"entity": "salesOrder", "action": "createSalesInvoice", "id": "1"})


async def test_the_two_actions_with_and_without_an_id_are_both_reachable():
    c = FakeClient()
    await call(srv(c), "weclapp_action", {"entity": "document", "action": "collection/copy", "dry_run": False, "body": {}})
    await call(srv(c), "weclapp_action", {"entity": "document", "action": "copy", "id": "4", "dry_run": False, "body": {}})
    assert [p for _, p, *_ in c.calls] == ["/document/copy", "/document/id/4/copy"]


async def test_a_text_file_such_as_a_csv_export_comes_back_as_text():
    c = FakeClient()
    c.response = RawResponse(b"Artikel;Menge\nA;1", "text/csv", "export.csv")
    res = await srv(c).call_tool(
        "weclapp_file", {"entity": "purchaseOrderRequest", "action": "exportItemsAsCsv", "id": "2", "dry_run": False}
    )
    assert blocks_of(res)[1].resource.text == "Artikel;Menge\nA;1"


async def test_file_arguments_that_do_not_fit_the_action_are_refused():
    c = FakeClient()
    b64 = base64.b64encode(b"x").decode()
    for args, match in (
        ({"entity": "quotation", "action": "downloadLatestQuotationPdf", "id": "5", "file_base64": b64}, "no file_base64"),
        ({"entity": "quotation", "action": "createQuotationPdf", "id": "5", "file_base64": b64}, "no file_base64"),
        ({"entity": "quotation", "action": "downloadLatestQuotationPdf"}, "needs an id"),
        ({"entity": "purchaseInvoice", "action": "startInvoiceDocumentProcessing/multipartUpload", "id": "1"}, "takes no id"),
    ):
        with pytest.raises(Exception, match=match):
            await srv(c).call_tool("weclapp_file", args)
    assert c.calls == []


async def test_deletes_and_file_calls_are_in_the_history():
    from weclapp_mcp.history import History

    h = History(":memory:")
    c = FakeClient()
    c.response = pdf()
    mcp = srv(c, delete=True, history=h)
    await mcp.call_tool("weclapp_file", {"entity": "quotation", "action": "downloadLatestQuotationPdf", "id": "5"})
    c.response = {"text": ""}
    await mcp.call_tool("weclapp_delete", {"entity": "party", "id": "7", "dry_run": False})
    rows = h.query(include_reads=True)
    assert [(r["tool"], r["kind"], r["record_id"]) for r in rows] == [("weclapp_delete", "write", "7"), ("weclapp_file", "read", "5")]


@pytest.mark.parametrize(
    "ctype,kind", [("image/png", "image"), ("image/webp", "image"), ("image/tiff", "resource"), ("image/bmp", "resource")]
)
async def test_only_images_clients_can_show_come_back_as_images(ctype, kind):
    c = FakeClient()
    c.response = RawResponse(b"IMG", ctype, "bild")
    blocks = blocks_of(await srv(c, write=False).call_tool("weclapp_file", {"entity": "party", "action": "downloadImage", "id": "1"}))
    assert blocks[1].type == kind


async def test_line_wrapped_base64_is_accepted():
    c = FakeClient()
    wrapped = "\n".join(base64.b64encode(b"hello world, this is a file").decode()[i : i + 8] for i in range(0, 36, 8))
    args = {
        "entity": "article",
        "action": "uploadArticleImage",
        "id": "9",
        "params": {"name": "n"},
        "file_base64": wrapped,
        "dry_run": False,
    }
    await call(srv(c), "weclapp_file", {**args, "filename": "a.png"})
    assert c.extra["content"] == b"hello world, this is a file"
