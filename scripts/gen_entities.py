"""Build src/weclapp_mcp/entities.json from the official weclapp OpenAPI v2 spec.

Run: python scripts/gen_entities.py scripts/openapi_v2.yaml (download the spec from your own weclapp tenant, it is not part of this repo)
"""

import json
import sys
from pathlib import Path

import yaml


def collect_props(schemas: dict, node: dict, seen: frozenset = frozenset()) -> dict:
    """Merge properties of a schema, following allOf and $ref."""
    props: dict = {}
    ref = node.get("$ref")
    if ref:
        name = ref.rsplit("/", 1)[-1]
        if name in seen or name not in schemas:
            return props
        return collect_props(schemas, schemas[name], seen | {name})
    for part in node.get("allOf", []):
        props.update(collect_props(schemas, part, seen))
    props.update(node.get("properties") or {})
    return props


def file_kind(op: dict) -> str | None:
    """How an operation moves files: 'in' (raw body upload), 'multipart', 'out' (file response), or None for plain JSON."""
    req = set(((op.get("requestBody") or {}).get("content") or {}).keys())
    res = {k for r in op.get("responses", {}).values() if isinstance(r, dict) for k in (r.get("content") or {})}
    if "multipart/form-data" in req:
        return "multipart"
    if req - {"application/json"}:
        return "in"
    if res - {"application/json"}:
        return "out"
    return None


def collect_actions(spec: dict) -> dict:
    """Actions are the endpoints beyond list/get/count/create/update/delete, e.g. /salesOrder/id/{id}/createSalesInvoice."""
    params = spec["components"].get("parameters", {})
    out: dict = {}
    for path, ops in spec["paths"].items():
        parts = path.strip("/").split("/")
        if len(parts) == 1 or parts[1] == "count" or (len(parts) == 3 and parts[1] == "id"):
            continue
        if len(parts) == 4 and parts[1] == "id" and parts[2] == "{id}":
            entity, action, scope = parts[0], parts[3], "id"
        elif len(parts) in (2, 3) and parts[1] != "id":
            entity, action, scope = parts[0], "/".join(parts[1:]), "collection"
        else:
            continue
        for method in ("get", "post"):
            op = ops.get(method)
            if not op:
                continue
            query = []
            for p in op.get("parameters", []):
                p = params[p["$ref"].rsplit("/", 1)[-1]] if "$ref" in p else p
                if p.get("in") == "query":
                    query.append(p["name"])
            spec_out = {"method": method.upper(), "scope": scope, "body": "requestBody" in op, "query": sorted(query)}
            if kind := file_kind(op):
                spec_out["file"] = kind
            key = action
            if scope == "collection" and action in out.get(entity, {}):  # same name with and without an id, e.g. document upload
                key = f"collection/{action}"
            elif scope == "id" and out.get(entity, {}).get(action, {}).get("scope") == "collection":
                out[entity][f"collection/{action}"] = out[entity].pop(action)
                out[entity][f"collection/{action}"]["name"] = action
            if key != action:
                spec_out["name"] = action
            out.setdefault(entity, {})[key] = spec_out
    return out


def main(spec_path: str) -> None:
    spec = yaml.safe_load(Path(spec_path).read_text())
    schemas = spec["components"]["schemas"]
    out = {}
    for path, ops in spec["paths"].items():
        parts = path.strip("/").split("/")
        if len(parts) != 1:
            continue
        name = parts[0]
        methods = sorted(m for m in ops if m in ("get", "post"))
        has_count = f"/{name}/count" in spec["paths"]
        by_id = spec["paths"].get(f"/{name}/id/{{id}}", {})
        props = {}
        for pname, p in collect_props(schemas, schemas.get(name, {})).items():
            kind = p.get("format") or p.get("type") or "object"
            if p.get("readOnly"):
                kind += ",readOnly"
            if (p.get("x-weclapp") or {}).get("filterable") is False:
                kind += ",nofilter"
            props[pname] = kind
        out[name] = {
            "list": "get" in methods,
            "create": "post" in methods,
            "get": "get" in by_id,
            "update": "put" in by_id,
            "delete": "delete" in by_id,
            "count": has_count,
            "fields": props,
        }
    for entity, actions in collect_actions(spec).items():
        out.setdefault(
            entity, {"list": False, "create": False, "get": False, "update": False, "delete": False, "count": False, "fields": {}}
        )["actions"] = actions
    dest = Path(__file__).parent.parent / "src" / "weclapp_mcp" / "entities.json"
    dest.write_text(json.dumps(out, separators=(",", ":"), sort_keys=True))
    fields = sum(len(e["fields"]) for e in out.values())
    actions = sum(len(e.get("actions", {})) for e in out.values())
    print(f"{len(out)} entities, {fields} fields, {actions} actions -> {dest}")


if __name__ == "__main__":
    main(sys.argv[1])
