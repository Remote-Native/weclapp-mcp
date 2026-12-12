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
_FILTER_KEY = re.compile(rf"^(?:or[A-Za-z0-9]*-)?{_PROP}-(?:eq|ne|lt|gt|le|ge|null|notnull|like|notlike|ilike|notilike|in|notin)$")
_SORT = re.compile(rf"^-?{_PROP}(?:,-?{_PROP})*$")
_PROPS = re.compile(rf"^{_PROP}(?:,{_PROP})*$")


# weclapp has no separate lead, customer, supplier or contact resources: they are all 'party'.
_PARTY_ALIASES = {"lead", "customer", "supplier", "contact", "person", "organization", "company"}

# Actions that abort jobs or reconfigure the whole system. This server never offers those, not even in delete mode.
_BLOCKED_ACTIONS = {"createDemoTestSystem", "resetSystemTaxes", "abort", "enableUserRolesDuringTrial", "disableUserRolesDuringTrial"}
# 'collection/copy' is the variant without an id where both exist; a few names have two parts.
_ACTION = re.compile(r"^(?:collection/)?[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z][A-Za-z0-9]*)?$")


def is_deleting(action: str) -> bool:
    name = action.rsplit("/", 1)[-1]
    return "delete" in name.lower() or name.startswith("remove")


def check_entity(name: str, operation: str) -> str:
    ent = entities().get(name) if isinstance(name, str) else None
    if ent is None:
        if isinstance(name, str) and name.lower() in _PARTY_ALIASES:
            raise ValidationError(
                f"unknown entity {name!r}: weclapp has no such resource. Leads, customers, suppliers and contacts are all entity 'party' "
                "(lead = customer false, contact person = partyType PERSON with parentPartyId; see weclapp_fields party)"
            )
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


def check_action(entity: str, action: str, allow_delete: bool = False) -> dict:
    """Look up an action such as salesOrder/createSalesInvoice in the catalogue. Deleting actions need allow_delete."""
    ent = entities().get(entity) if isinstance(entity, str) else None
    if ent is None:
        raise ValidationError(f"unknown entity {entity!r}; call weclapp_entities for the list")
    if not isinstance(action, str) or not _ACTION.match(action) or action not in ent.get("actions", {}):
        raise ValidationError(f"unknown action {action!r} for {entity!r}; weclapp_entities lists the available actions")
    if action in _BLOCKED_ACTIONS:
        raise ValidationError(f"action {action!r} is not available through this server (it reconfigures the system)")
    if is_deleting(action) and not allow_delete:
        raise ValidationError(f"action {action!r} deletes data; deleting is switched off on this server")
    return ent["actions"][action]


def check_action_query(entity: str, action: str, params: dict | None, allow_delete: bool = False) -> dict[str, str]:
    allowed = set(check_action(entity, action, allow_delete)["query"])
    out: dict[str, str] = {}
    for key, value in (params or {}).items():
        if key not in allowed:
            raise ValidationError(f"unknown parameter {key!r}; this action takes: {', '.join(sorted(allowed)) or 'no parameters'}")
        if isinstance(value, (list, dict)):
            raise ValidationError(f"parameter {key!r} must be a single value")
        out[key] = str(value).lower() if isinstance(value, bool) else str(value)
    return out
