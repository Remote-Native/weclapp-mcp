"""MCP tools. Read-only unless write_enabled; there is deliberately no delete tool."""

import contextlib
import functools
import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import validation as v
from .client import WeclappError, current_user
from .history import History

INSTRUCTIONS = (
    "Tools for the weclapp ERP REST API v2. Start with weclapp_entities, then weclapp_fields to see "
    "real field names (guessed names fail). Filters are a dict like {'company-ilike': '%acme%'}; "
    "'-null' and '-notnull' take an empty value. Leads, customers, suppliers and contact persons are all entity 'party' "
    "(there is no 'lead' or 'contact' entity): customers have customerNumber, suppliers supplierNumber; "
    "a lead is a party with customer=false (leadStatus NEW, QUALIFIED, ...); a contact person is partyType PERSON with "
    "parentPartyId = the company's id. Always run weclapp_create with dry_run=true first. Dates are Unix milliseconds. "
    "Workflow steps such as turning an order into an invoice are actions: see 'actions' in weclapp_entities and use weclapp_action."
)


def _dump(data: Any, max_chars: int) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text
    return json.dumps(
        {"truncated": True, "note": "result too large; use filters, properties or a smaller page_size", "preview": text[: max_chars // 2]},
        ensure_ascii=False,
    )


def _action_allowed(entity: str, action: str) -> bool:
    try:
        v.check_action(entity, action)
    except v.ValidationError:
        return False
    return True


_HISTORY_MAX = 200
_READ_TOOLS = {"weclapp_list", "weclapp_get", "weclapp_count"}


def _kind(tool: str, kw: dict) -> str:
    if tool == "weclapp_action":
        try:
            return "read" if v.check_action(kw.get("entity") or "", kw.get("action") or "")["method"] == "GET" else "write"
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
                history.record(**fields, status="error", error=str(exc), detail=_detail(kw, status))
                raise
            if tool == "weclapp_create" and not fields["dry_run"]:
                with contextlib.suppress(ValueError, AttributeError):  # a truncated result simply has no id to read
                    fields["record_id"] = str(json.loads(result).get("id") or "") or None
            history.record(**fields, detail=_detail(kw))
            return result

        return wrapper

    return track


def build_server(
    client, write_enabled: bool = False, max_chars: int = 60000, allowed_hosts: list[str] | None = None, history: History | None = None
) -> FastMCP:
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
        """List the weclapp entities and what each supports (list, get, count, create, update)."""
        ents = {n: [op for op in ("list", "get", "count", "create", "update") if e[op]] for n, e in v.entities().items()}
        actions = {n: sorted(a for a in e["actions"] if _action_allowed(n, a)) for n, e in v.entities().items() if e.get("actions")}
        return _dump({"entities": ents, "actions": {n: a for n, a in actions.items() if a}}, max_chars)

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
        params are the documented query parameters. No delete actions; PDF, image and file endpoints are not supported."""
        spec = v.check_action(entity, action)
        if spec["scope"] == "id":
            if id is None:
                raise v.ValidationError(f"action {action!r} needs an id")
            path = f"/{entity}/id/{v.check_id(id)}/{action}"
        else:
            if id is not None:
                raise v.ValidationError(f"action {action!r} takes no id")
            path = f"/{entity}/{action}"
        query = v.check_action_query(entity, action, params) or None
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
