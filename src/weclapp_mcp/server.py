"""MCP tools. Read-only unless write_enabled; there is deliberately no delete tool."""
import json
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from . import validation as v

INSTRUCTIONS = (
    "Tools for the weclapp ERP REST API v2. Start with weclapp_entities, then weclapp_fields to see "
    "real field names (guessed names fail). Filters are a dict like {'company-ilike': '%acme%'}; "
    "'-null' and '-notnull' take an empty value. Customers and suppliers are both entity 'party': "
    "filter 'customerNumber-notnull' or 'supplierNumber-notnull'. Dates are Unix milliseconds."
)


def _dump(data: Any, max_chars: int) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return text
    return json.dumps(
        {"truncated": True, "note": "result too large; use filters, properties or a smaller page_size",
         "preview": text[: max_chars // 2]},
        ensure_ascii=False,
    )


def build_server(client, write_enabled: bool = False, max_chars: int = 60000,
                 allowed_hosts: list[str] | None = None) -> FastMCP:
    security = None
    if allowed_hosts:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
            allowed_origins=[f"https://{h}" for h in allowed_hosts],
        )
    mcp = FastMCP("weclapp", instructions=INSTRUCTIONS, stateless_http=True, json_response=True,
                  transport_security=security)

    @mcp.tool()
    async def weclapp_entities() -> str:
        """List the weclapp entities and what each supports (list, get, count, create, update)."""
        ents = {
            n: [op for op in ("list", "get", "count", "create", "update") if e[op]]
            for n, e in v.entities().items()
        }
        return _dump({"entities": ents}, max_chars)

    @mcp.tool()
    async def weclapp_fields(entity: str) -> str:
        """Field names and types of an entity ('nofilter' = cannot be used in filters, 'readOnly')."""
        v.check_entity(entity, "list")
        return _dump({"entity": entity, "fields": v.entities()[entity]["fields"]}, max_chars)

    @mcp.tool()
    async def weclapp_list(entity: str, filters: dict | None = None, sort: str | None = None,
                           page: int = 1, page_size: int = 25, properties: str | None = None) -> str:
        """Query records. filters: {'<field>-<op>': value}; ops: eq ne lt gt le ge null notnull like
        notlike ilike notilike in notin. sort: '-lastModifiedDate,name'. properties: 'id,company'."""
        v.check_entity(entity, "list")
        params: dict[str, Any] = {"page": page, "pageSize": v.check_page_size(page_size)}
        if sort := v.check_sort(sort):
            params["sort"] = sort
        if props := v.check_properties(properties):
            params["properties"] = props
        params.update(v.check_filters(filters))
        return _dump(await client.request("GET", f"/{entity}", params=params), max_chars)

    @mcp.tool()
    async def weclapp_get(entity: str, id: str, properties: str | None = None) -> str:
        """Read one record by id."""
        v.check_entity(entity, "get")
        params = {}
        if props := v.check_properties(properties):
            params["properties"] = props
        return _dump(await client.request("GET", f"/{entity}/id/{v.check_id(id)}", params=params or None), max_chars)

    @mcp.tool()
    async def weclapp_count(entity: str, filters: dict | None = None) -> str:
        """Count records matching the filters."""
        v.check_entity(entity, "count")
        return _dump(await client.request("GET", f"/{entity}/count", params=v.check_filters(filters) or None), max_chars)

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
