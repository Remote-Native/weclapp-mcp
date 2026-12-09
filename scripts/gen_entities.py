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
            "count": has_count,
            "fields": props,
        }
    dest = Path(__file__).parent.parent / "src" / "weclapp_mcp" / "entities.json"
    dest.write_text(json.dumps(out, separators=(",", ":"), sort_keys=True))
    print(f"{len(out)} entities, {sum(len(e['fields']) for e in out.values())} fields -> {dest}")


if __name__ == "__main__":
    main(sys.argv[1])
