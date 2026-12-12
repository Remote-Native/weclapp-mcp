"""MCP tools. Read-only unless write_enabled; there is deliberately no delete tool."""

import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import validation as v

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


def build_server(client, write_enabled: bool = False, max_chars: int = 60000, allowed_hosts: list[str] | None = None) -> FastMCP:
    security = None
    if allowed_hosts:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[f"https://{h}" for h in allowed_hosts],
        )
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
    async def weclapp_count(entity: str, filters: dict | None = None) -> str:
        """Count records matching the filters."""
        v.check_entity(entity, "count")
        return _dump(await client.request("GET", f"/{entity}/count", params=v.check_filters(filters) or None), max_chars)

    @mcp.tool()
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
        async def weclapp_create(entity: str, body: dict, dry_run: bool = True) -> str:
            """Create a record. dry_run=True (default) only validates; set dry_run=false to really create."""
            v.check_entity(entity, "create")
            params = {"dryRun": "true"} if dry_run else None
            return _dump(await client.request("POST", f"/{entity}", params=params, json=body), max_chars)

        @mcp.tool()
        async def weclapp_update(entity: str, id: str, body: dict, dry_run: bool = True) -> str:
            """Partially update a record (only the fields in body change). dry_run=True by default."""
            v.check_entity(entity, "update")
            params = {"ignoreMissingProperties": "true"}
            if dry_run:
                params["dryRun"] = "true"
            return _dump(await client.request("PUT", f"/{entity}/id/{v.check_id(id)}", params=params, json=body), max_chars)

    return mcp
