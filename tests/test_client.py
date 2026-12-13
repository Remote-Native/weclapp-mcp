import httpx
import pytest

from weclapp_mcp.client import WeclappClient, WeclappError

TOKEN = "s3cret-token-value"


def make(handler, **kw):
    transport = httpx.MockTransport(handler)
    return WeclappClient("acme", TOKEN, http=httpx.AsyncClient(transport=transport), backoff=0, **kw)


async def test_sends_token_header_and_tenant_url():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["tok"] = req.headers.get("AuthenticationToken")
        return httpx.Response(200, json={"result": []})

    out = await make(handler).request("GET", "/party", params={"pageSize": 5})
    assert seen["url"] == "https://acme.weclapp.com/webapp/api/v2/party?pageSize=5"
    assert seen["tok"] == TOKEN
    assert out == {"result": []}


@pytest.mark.parametrize("bad", ["", "evil.com/x", "a b", "acme.weclapp.com", "-x", "x" * 64, "ACME"])
def test_tenant_validated(bad):
    with pytest.raises(ValueError):
        WeclappClient(bad, TOKEN)


async def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, json={"ok": 1})

    assert await make(handler).request("GET", "/party") == {"ok": 1}
    assert calls["n"] == 3


async def test_gives_up_after_retries():
    def handler(req):
        return httpx.Response(429)

    with pytest.raises(WeclappError) as e:
        await make(handler).request("GET", "/party")
    assert e.value.status == 429


async def test_error_message_has_status_and_detail_but_never_token():
    def handler(req):
        return httpx.Response(400, json={"detail": "bad filter", "echo": TOKEN})

    with pytest.raises(WeclappError) as e:
        await make(handler).request("GET", "/party")
    assert e.value.status == 400
    assert "bad filter" in str(e.value)
    assert TOKEN not in str(e.value)


async def test_non_json_ok_response():
    def handler(req):
        return httpx.Response(200, text="plain")

    assert await make(handler).request("GET", "/x") == {"text": "plain"}


async def test_network_error_becomes_weclapp_error():
    def handler(req):
        raise httpx.ConnectError("boom")

    with pytest.raises(WeclappError):
        await make(handler).request("GET", "/party")


async def test_post_sends_json_body():
    seen = {}

    def handler(req: httpx.Request):
        seen["body"] = req.content
        seen["method"] = req.method
        return httpx.Response(201, json={"id": "1"})

    await make(handler).request("POST", "/party", params={"dryRun": "true"}, json={"company": "A"})
    assert seen["method"] == "POST"
    assert b'"company"' in seen["body"]


async def test_aclose():
    await make(lambda r: httpx.Response(200, json={})).aclose()


@pytest.mark.parametrize("status", [502, 503, 504])
async def test_a_write_is_not_retried_after_a_gateway_error(status):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(status)

    with pytest.raises(WeclappError):
        await make(handler).request("POST", "/salesInvoice", json={"a": 1})
    assert calls["n"] == 1  # weclapp may already have created the record


async def test_a_write_is_still_retried_on_429_because_nothing_was_executed():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else httpx.Response(200, json={"id": "1"})

    assert await make(handler).request("POST", "/party", json={}) == {"id": "1"}
    assert calls["n"] == 3


async def test_a_read_is_retried_after_a_gateway_error():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 2 else httpx.Response(200, json={"ok": 1})

    assert await make(handler).request("GET", "/party") == {"ok": 1}


async def test_raw_download_returns_bytes_type_and_file_name():
    def handler(req):
        return httpx.Response(
            200,
            content=b"%PDF-1",
            headers={"content-type": "application/pdf", "content-disposition": 'attachment; filename="Angebot 7.pdf"'},
        )

    from weclapp_mcp.client import RawResponse

    out = await make(handler).request("GET", "/quotation/id/1/downloadLatestQuotationPdf", raw=True)
    assert out == RawResponse(b"%PDF-1", "application/pdf", "Angebot 7.pdf")


async def test_raw_download_of_an_error_is_still_an_error():
    with pytest.raises(WeclappError, match="404"):
        await make(lambda req: httpx.Response(404, json={"detail": "nicht da"})).request("GET", "/x", raw=True)


async def test_upload_sends_bytes_with_the_given_content_type_and_multipart_sends_files():
    seen = []

    def handler(req):
        seen.append((req.headers["content-type"], req.content))
        return httpx.Response(200, json={"id": "1"})

    c = make(handler)
    await c.request("POST", "/article/id/1/uploadArticleImage", params={"name": "a"}, content=b"PNGDATA", content_type="image/png")
    await c.request("POST", "/purchaseInvoice/x", files={"filename": ("r.xml", b"<x/>", "application/xml")})
    assert seen[0] == ("image/png", b"PNGDATA") and seen[1][0].startswith("multipart/form-data") and b"<x/>" in seen[1][1]


async def test_an_empty_delete_response_is_not_an_error_and_a_failed_delete_is_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(204)

    assert await make(handler).request("DELETE", "/party/id/1") == {"text": ""}
    calls["n"] = 0

    def gateway(req):
        calls["n"] += 1
        return httpx.Response(502)

    with pytest.raises(WeclappError):
        await make(gateway).request("DELETE", "/party/id/1")
    assert calls["n"] == 1


@pytest.mark.parametrize(
    "disposition,name",
    [
        ("attachment; filename*=UTF-8''Angebot%20M%C3%BCller.pdf", "Angebot Müller.pdf"),
        ("attachment; filename=\"a.pdf\"; filename*=UTF-8''b%20c.pdf", "b c.pdf"),
        ('inline; filename="Angebot 7.pdf"', "Angebot 7.pdf"),
        ("inline", None),
    ],
)
async def test_file_names_from_content_disposition(disposition, name):
    from weclapp_mcp.client import RawResponse

    handler = lambda req: httpx.Response(200, content=b"x", headers={"content-type": "application/pdf", "content-disposition": disposition})  # noqa: E731
    assert await make(handler).request("GET", "/x", raw=True) == RawResponse(b"x", "application/pdf", name)
