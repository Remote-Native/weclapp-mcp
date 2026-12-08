"""Input validation. Everything an agent passes ends up in a URL, so be strict."""
import json
import re
from functools import lru_cache
from importlib import resources


class ValidationError(ValueError):
    pass


@lru_cache(maxsize=1)
def entities() -> dict:
    return json.loads(resources.files("weclapp_mcp").joinpath("entities.json").read_text())


_ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_PROP = r"[A-Za-z][A-Za-z0-9_.]*"
_FILTER_KEY = re.compile(
    rf"^(?:or[A-Za-z0-9]*-)?{_PROP}-(?:eq|ne|lt|gt|le|ge|null|notnull|like|notlike|ilike|notilike|in|notin)$"
)
_SORT = re.compile(rf"^-?{_PROP}(?:,-?{_PROP})*$")
_PROPS = re.compile(rf"^{_PROP}(?:,{_PROP})*$")


def check_entity(name: str, operation: str) -> str:
    ent = entities().get(name) if isinstance(name, str) else None
    if ent is None:
        raise ValidationError(f"unknown entity {name!r}; call weclapp_entities for the list")
    if not ent.get(operation):
        raise ValidationError(f"entity {name!r} does not support {operation}")
    return name


def check_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise ValidationError("id must be 1-64 characters of letters, digits, '_' or '-'")
    return value


def check_filters(filters: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in (filters or {}).items():
        if not _FILTER_KEY.match(key):
            raise ValidationError(
                f"invalid filter {key!r}; use <property>-<operator>, operators: "
                "eq ne lt gt le ge null notnull like notlike ilike notilike in notin"
            )
        if isinstance(value, (list, dict)):
            out[key] = json.dumps(value)
        elif value is None:
            out[key] = ""
        else:
            out[key] = str(value)
    return out


def check_sort(sort: str | None) -> str | None:
    if sort is None:
        return None
    if not _SORT.match(sort):
        raise ValidationError("sort must be like '-lastModifiedDate,name'")
    return sort


def check_properties(props: str | None) -> str | None:
    if props is None:
        return None
    if not _PROPS.match(props):
        raise ValidationError("properties must be a comma separated list of field names")
    return props


def check_page_size(n: int) -> int:
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 1000:
        raise ValidationError("page_size must be between 1 and 1000")
    return n
