"""MCP tools. Read-only unless write_enabled; there is deliberately no delete tool."""

import base64
import contextlib
import functools
import hashlib
import json
import logging
import mimetypes
from typing import Any
from urllib.parse import quote

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import BlobResourceContents, ContentBlock, EmbeddedResource, ImageContent, TextContent, TextResourceContents
from pydantic import AnyUrl

from . import validation as v
from .client import RawResponse, WeclappError, current_user
from .history import History

INSTRUCTIONS = (
    "Tools for the weclapp ERP REST API v2. Start with weclapp_entities, then weclapp_fields to see "
    "real field names (guessed names fail). Filters are a dict like {'company-ilike': '%acme%'}; "
    "'-null' and '-notnull' take an empty value. Leads, customers, suppliers and contact persons are all entity 'party' "
    "(there is no 'lead' or 'contact' entity): customers have customerNumber, suppliers supplierNumber; "
    "a lead is a party with customer=false (leadStatus NEW, QUALIFIED, ...); a contact person is partyType PERSON with "
    "parentPartyId = the company's id. Always run weclapp_create with dry_run=true first. Dates are Unix milliseconds. "
    "Workflow steps such as turning an order into an invoice are actions: see 'actions' in weclapp_entities and use weclapp_action. "
    "PDFs, images and other files (download a quotation PDF, upload an article image or a document) go through weclapp_file; "
    "see 'files' in weclapp_entities. Deleting is only possible where the server has delete mode on (weclapp_delete); "
    "preview with dry_run=true and get the user's explicit confirmation before deleting anything."
)


def _dump(data: Any, max_chars: int) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text
    return json.dumps(
        {"truncated": True, "note": "result too large; use filters, properties or a smaller page_size", "preview": text[: max_chars // 2]},
        ensure_ascii=False,
    )


def _action_allowed(entity: str, action: str, allow_delete: bool) -> bool:
    try:
        v.check_action(entity, action, allow_delete)
    except v.ValidationError:
        return False
    return True


_PREVIEW_FIELDS = 15
_SHOWABLE_IMAGES = {"image/png", "image/jpeg", "image/gif", "image/webp"}  # what Claude displays; others go as a file


def _preview(record: Any) -> dict:
    """The plain fields of a record (no lists or nested objects), to show what a delete would remove."""
    if not isinstance(record, dict):
        return {}
    plain = {k: val for k, val in record.items() if isinstance(val, (str, int, float, bool))}
    return dict(list(plain.items())[:_PREVIEW_FIELDS])


def _file_blocks(raw: RawResponse, uri: str, max_bytes: int) -> list[ContentBlock]:
    meta: dict[str, Any] = {"filename": raw.filename, "content_type": raw.content_type, "bytes": len(raw.content)}
    if len(raw.content) > max_bytes:
        meta["note"] = f"the file is too large to return here (limit {max_bytes} bytes); download it in weclapp"
        return [TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]
    blocks: list[ContentBlock] = [TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]
    data = base64.b64encode(raw.content).decode()
    if raw.content_type in _SHOWABLE_IMAGES:
        blocks.append(ImageContent(type="image", data=data, mimeType=raw.content_type))
    elif raw.content_type.startswith("text/") or raw.content_type == "application/json":
        text = raw.content.decode("utf-8", errors="replace")
        blocks.append(
            EmbeddedResource(type="resource", resource=TextResourceContents(uri=AnyUrl(uri), mimeType=raw.content_type, text=text))
        )
    else:
        blocks.append(
            EmbeddedResource(type="resource", resource=BlobResourceContents(uri=AnyUrl(uri), mimeType=raw.content_type, blob=data))
        )
    return blocks


def _decode_upload(file_base64: str | None, max_bytes: int) -> bytes:
    if not file_base64:
        raise v.ValidationError("this action uploads a file: pass its content as file_base64 (and its name as filename)")
    file_base64 = "".join(file_base64.split())  # line-wrapped base64 (MIME style) is fine
    if len(file_base64) > max_bytes * 4 // 3 + 4:
        raise v.ValidationError(f"the file is larger than {max_bytes} bytes")
    try:
        data = base64.b64decode(file_base64, validate=True)
    except ValueError:
        raise v.ValidationError("file_base64 is not valid base64") from None
    if len(data) > max_bytes:
        raise v.ValidationError(f"the file is larger than {max_bytes} bytes")
    return data


_HISTORY_MAX = 200
_READ_TOOLS = {"weclapp_list", "weclapp_get", "weclapp_count"}


def _kind(tool: str, kw: dict) -> str:
    if tool in ("weclapp_action", "weclapp_file"):
        try:
            return "read" if v.check_action(kw.get("entity") or "", kw.get("action") or "", True)["method"] == "GET" else "write"
        except v.ValidationError:
            return "write"
    return "read" if tool in _READ_TOOLS else "write"


def _detail(kw: dict, status: int | None = None) -> dict | None:
    """Names only: which fields were sent, which filters were used, which action ran. Never the values."""
    detail: dict[str, Any] = {}
    if isinstance(kw.get("body"), dict):
        detail["fields"] = sorted(kw["body"])
    if isinstance(kw.get("filters"), dict):
        detail["filters"] = sorted(kw["filters"])
    if kw.get("action"):
        detail["action"] = str(kw["action"])[:60]
    if status:
        detail["http_status"] = status
    return detail or None


def _safe_record(history: History, **row) -> None:
    """The history is a record of what happened, never a reason for a call to fail or to report a different error."""
    try:
        history.record(**row)
    except Exception:  # noqa: BLE001 - any storage failure (disk full, locked, read-only) is only logged
        logging.getLogger(__name__).exception("could not write the history entry")


def _tracker(history: History | None):
    """Decorator for the data tools: writes the call, its outcome and its error to the history, then returns the result as is."""
    if history is None:
        return lambda fn: fn

    def track(fn):
        tool = fn.__name__

        @functools.wraps(fn)
        async def wrapper(**kw):
            kind = _kind(tool, kw)
            fields = {
                "user": current_user.get() or "unknown",
                "tool": tool,
                "entity": kw.get("entity") if isinstance(kw.get("entity"), str) else None,
                "record_id": str(kw["id"])[:64] if kw.get("id") is not None else None,
                "kind": kind,
                "dry_run": kind == "write" and bool(kw.get("dry_run", True)),
            }
            try:
                result = await fn(**kw)
            except Exception as exc:
                status = exc.status if isinstance(exc, WeclappError) else None
                _safe_record(history, **fields, status="error", error=str(exc), detail=_detail(kw, status))
                raise
            if tool == "weclapp_create" and not fields["dry_run"]:
                with contextlib.suppress(ValueError, AttributeError):  # a truncated result simply has no id to read
                    fields["record_id"] = str(json.loads(result).get("id") or "") or None
            _safe_record(history, **fields, detail=_detail(kw))
            return result

        return wrapper

    return track


def build_server(
    client,
    write_enabled: bool = False,
    max_chars: int = 60000,
    allowed_hosts: list[str] | None = None,
    history: History | None = None,
    delete_enabled: bool = False,
    max_file_bytes: int = 3_000_000,
) -> FastMCP:
    can_delete = write_enabled and delete_enabled
    security = None
    if allowed_hosts:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[f"https://{h}" for h in allowed_hosts],
        )
    track = _tracker(history)
    mcp = FastMCP("weclapp MCP", instructions=INSTRUCTIONS, stateless_http=True, json_response=True, transport_security=security)

    @mcp.tool()
    async def weclapp_entities() -> str:
        """List the weclapp entities and what each supports (list, get, count, create, update), the workflow actions
        (weclapp_action), the file endpoints (weclapp_file) and, in delete mode, which entities can be deleted."""
        cat = v.entities()
        ents = {n: [op for op in ("list", "get", "count", "create", "update") if e[op]] for n, e in cat.items()}

        def pick(files: bool) -> dict:
            out = {}
            for n, e in cat.items():
                names = sorted(
                    a for a, s in e.get("actions", {}).items() if bool(s.get("file")) == files and _action_allowed(n, a, can_delete)
                )
                if names:
                    out[n] = names
            return out

        result: dict[str, Any] = {"entities": ents, "actions": pick(False), "files": pick(True)}
        if can_delete:
            result["deletable"] = sorted(n for n, e in cat.items() if e.get("delete"))
        return _dump(result, max_chars)

    @mcp.tool()
    async def weclapp_fields(entity: str) -> str:
        """Field names and types of an entity ('nofilter' = cannot be used in filters, 'readOnly')."""
        v.check_entity(entity, "list")
        return _dump({"entity": entity, "fields": v.entities()[entity]["fields"]}, max_chars)

    @mcp.tool()
    @track
    async def weclapp_list(
        entity: str,
        filters: dict | None = None,
        sort: str | None = None,
        page: int = 1,
        page_size: int = 25,
        properties: str | None = None,
        include_referenced: bool = False,
        additional_properties: str | None = None,
    ) -> str:
        """Query records. filters: {'<field>-<op>': value}; ops: eq ne lt gt le ge null notnull like
        notlike ilike notilike in notin. sort: '-lastModifiedDate,name'. properties: 'id,company'.
        include_referenced adds the records that ids point to; additional_properties: extra computed fields."""
        v.check_entity(entity, "list")
        params: dict[str, Any] = {"page": page, "pageSize": v.check_page_size(page_size)}
        if sort := v.check_sort(sort):
            params["sort"] = sort
        if props := v.check_properties(properties):
            params["properties"] = props
        if include_referenced:
            params["includeReferencedEntities"] = "true"
        if extra := v.check_properties(additional_properties):
            params["additionalProperties"] = extra
        params.update(v.check_filters(filters))
        return _dump(await client.request("GET", f"/{entity}", params=params), max_chars)

    @mcp.tool()
    @track
    async def weclapp_get(entity: str, id: str, properties: str | None = None, include_referenced: bool = False) -> str:
        """Read one record by id. include_referenced adds the records that ids point to."""
        v.check_entity(entity, "get")
        params = {}
        if props := v.check_properties(properties):
            params["properties"] = props
        if include_referenced:
            params["includeReferencedEntities"] = "true"
        return _dump(await client.request("GET", f"/{entity}/id/{v.check_id(id)}", params=params or None), max_chars)

    @mcp.tool()
    @track
    async def weclapp_count(entity: str, filters: dict | None = None) -> str:
        """Count records matching the filters."""
        v.check_entity(entity, "count")
        return _dump(await client.request("GET", f"/{entity}/count", params=v.check_filters(filters) or None), max_chars)

    @mcp.tool()
    @track
    async def weclapp_action(
        entity: str, action: str, id: str | None = None, params: dict | None = None, body: dict | None = None, dry_run: bool = True
    ) -> str:
        """Run a weclapp workflow action, for example entity 'salesOrder', action 'createSalesInvoice', id '123'.
        weclapp_entities lists the actions per entity. Read-only actions (GET) run directly. Actions that change
        data need write mode and, like create and update, only preview (dry_run=true, nothing is sent) until dry_run=false.
        params are the documented query parameters. Deleting actions only work in delete mode. PDF, image and file
        endpoints are in weclapp_file."""
        spec = v.check_action(entity, action, can_delete)
        if spec.get("file"):
            raise v.ValidationError(f"action {action!r} sends or returns a file: use weclapp_file")
        if spec["scope"] == "id":
            if id is None:
                raise v.ValidationError(f"action {action!r} needs an id")
            path = f"/{entity}/id/{v.check_id(id)}/{spec.get('name', action)}"
        else:
            if id is not None:
                raise v.ValidationError(f"action {action!r} takes no id")
            path = f"/{entity}/{spec.get('name', action)}"
        query = v.check_action_query(entity, action, params, can_delete) or None
        if spec["method"] == "GET":
            return _dump(await client.request("GET", path, params=query), max_chars)
        if not write_enabled:
            raise v.ValidationError("this action changes data and write mode is off on this server")
        if dry_run:
            return _dump(
                {"dry_run": True, "would_call": f"POST {path}", "params": query, "body": body, "hint": "set dry_run=false to run it"},
                max_chars,
            )
        return _dump(await client.request("POST", path, params=query, json=body), max_chars)

    @mcp.tool(structured_output=False)
    @track
    async def weclapp_file(
        entity: str,
        action: str,
        id: str | None = None,
        params: dict | None = None,
        body: dict | None = None,
        file_base64: str | None = None,
        filename: str | None = None,
        dry_run: bool = True,
    ) -> list[ContentBlock]:
        """Download or upload files: PDFs, images, labels, CSV exports and documents. 'files' in weclapp_entities
        lists them, for example quotation/downloadLatestQuotationPdf (id = the quotation), article/uploadArticleImage
        (params name), document/collection/upload (params entityName, entityId, name). Downloads that only read (GET)
        run directly and return the file. Creating a PDF (POST) and every upload need write mode and only preview until
        dry_run=false. Uploads take the content as file_base64 plus filename; only small files are practical this way."""
        spec = v.check_action(entity, action, can_delete)
        kind = spec.get("file")
        if not kind:
            raise v.ValidationError(f"action {action!r} works with JSON, not files: use weclapp_action")
        name = spec.get("name", action)
        if spec["scope"] == "id":
            if id is None:
                raise v.ValidationError(f"action {action!r} needs an id")
            path = f"/{entity}/id/{v.check_id(id)}/{name}"
        else:
            if id is not None:
                raise v.ValidationError(f"action {action!r} takes no id")
            path = f"/{entity}/{name}"
        query = v.check_action_query(entity, action, params, can_delete) or None
        uri = f"weclapp://{entity}/{quote(id or 'all', safe='')}/{quote(name, safe='')}"
        if kind == "out" and spec["method"] == "GET":
            if file_base64 is not None:
                raise v.ValidationError(f"action {action!r} downloads a file and takes no file_base64")
            return _file_blocks(await client.request("GET", path, params=query, raw=True), uri, max_file_bytes)
        if not write_enabled:
            raise v.ValidationError("this action changes data and write mode is off on this server")
        if kind == "out":
            if file_base64 is not None:
                raise v.ValidationError(f"action {action!r} creates a file and takes no file_base64")
            if dry_run:
                preview = {
                    "dry_run": True,
                    "would_call": f"POST {path}",
                    "params": query,
                    "body": body,
                    "hint": "set dry_run=false to run it",
                }
                return [TextContent(type="text", text=_dump(preview, max_chars))]
            return _file_blocks(await client.request("POST", path, params=query, json=body, raw=True), uri, max_file_bytes)
        data = _decode_upload(file_base64, max_file_bytes)
        fname = (filename or "upload")[:200]
        ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        if dry_run:
            info = {"filename": fname, "content_type": ctype, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            preview = {"dry_run": True, "would_call": f"POST {path}", "params": query, "file": info, "hint": "set dry_run=false to upload"}
            return [TextContent(type="text", text=_dump(preview, max_chars))]
        if kind == "multipart":
            result = await client.request("POST", path, params=query, files={"filename": (fname, data, ctype)})
        else:
            result = await client.request("POST", path, params=query, content=data, content_type=ctype)
        return [TextContent(type="text", text=_dump(result, max_chars))]

    if can_delete:

        @mcp.tool()
        @track
        async def weclapp_delete(entity: str, id: str, dry_run: bool = True) -> str:
            """Delete a record. This cannot be undone. dry_run=true (default) shows the record and lets weclapp check
            whether it could be deleted, without deleting. Show that to the user and delete (dry_run=false) only after
            they have explicitly confirmed this record. 'deletable' in weclapp_entities lists what can be deleted."""
            v.check_entity(entity, "delete")
            path = f"/{entity}/id/{v.check_id(id)}"
            if dry_run:
                record = await client.request("GET", path)
                await client.request("DELETE", path, params={"dryRun": "true"})
                preview = {"dry_run": True, "would_delete": _preview(record), "check": "weclapp accepted the delete in dry-run mode"}
                return _dump({**preview, "hint": "after the user confirms, set dry_run=false to delete; this cannot be undone"}, max_chars)
            await client.request("DELETE", path)
            return _dump({"deleted": True, "entity": entity, "id": id}, max_chars)

    if write_enabled:

        @mcp.tool()
        @track
        async def weclapp_create(entity: str, body: dict, dry_run: bool = True) -> str:
            """Create a record. dry_run=True (default) only validates; set dry_run=false to really create."""
            v.check_entity(entity, "create")
            params = {"dryRun": "true"} if dry_run else None
            return _dump(await client.request("POST", f"/{entity}", params=params, json=body), max_chars)

        @mcp.tool()
        @track
        async def weclapp_update(entity: str, id: str, body: dict, dry_run: bool = True) -> str:
            """Partially update a record (only the fields in body change). dry_run=True by default."""
            v.check_entity(entity, "update")
            params = {"ignoreMissingProperties": "true"}
            if dry_run:
                params["dryRun"] = "true"
            return _dump(await client.request("PUT", f"/{entity}/id/{v.check_id(id)}", params=params, json=body), max_chars)

    if history is not None:

        @mcp.tool()
        async def weclapp_history(
            limit: int = 50,
            entity: str | None = None,
            record_id: str | None = None,
            user: str | None = None,
            include_reads: bool = False,
            include_dry_runs: bool = False,
            only_errors: bool = False,
            before_id: int | None = None,
        ) -> str:
            """What was done through this server and by whom, newest first: every change (create, update, action) and every
            failed call with its reason. Reads and dry runs are left out unless asked for. Filter by entity, record_id or user;
            for the next page pass the smallest id you have as before_id. It lists field names, filter names, ids and errors,
            never values. Everyone who can use this server sees the same history. Changes made in weclapp itself are not in it."""
            rows = history.query(
                max(1, min(limit, _HISTORY_MAX)), entity, record_id, user, include_reads, include_dry_runs, only_errors, before_id
            )
            return _dump({"events": rows, "note": "Only calls made through this server are listed."}, max_chars)

    return mcp
