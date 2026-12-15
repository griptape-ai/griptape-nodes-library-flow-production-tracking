"""Find's match inputs: one filter row whose value comes in on a wire, and joining the results back onto it.

`match`, `match_field` and `match_operator` add `[match_field, match_operator, match]` to Find's filters. The
value can be what another node made: the Tasks from a Find, a shot code from a text input, a date. That's how one Find
feeds the next (Versions whose `sg_task` is in these Tasks) without hand-writing a filter list.

With an entity or text match on `is` / `in`, Find also outputs `matched`: each wired record with what was found for it
attached under the entity type (`task["Version"]`) and a count (`task["Version_count"]`). `one_per` = latest keeps
only the first record per matched value, in the Find's order (newest first unless you set one).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from flow_tracking._kit.pending import is_pending
from flow_tracking.values import is_entity

MATCH_OPERATORS = ("in", "is", "not_in", "is_not", "greater_than", "less_than", "in_last", "contains", "starts_with")
LISTY = frozenset({"in", "not_in"})
JOINS = frozenset({"in", "is"})
ONE_PER = ("all", "latest")
DEFAULT_LATEST_ORDER = [{"field_name": "created_at", "direction": "desc"}, {"field_name": "id", "direction": "desc"}]


def _split_text(text: str) -> list[str]:
    parts = [p.strip() for chunk in text.splitlines() for p in chunk.split(",")]
    return [p for p in parts if p]


def match_items(value: Any) -> list[Any]:
    """The wired value as a list of match items: entities as they came, text split on commas and new lines."""
    if value is None or value == "" or value == []:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("[", "{"):
            try:
                return match_items(json.loads(text))
            except json.JSONDecodeError:
                pass
        return _split_text(text)
    if isinstance(value, list | tuple):
        out: list[Any] = []
        for item in value:
            out.extend(match_items(item) if isinstance(item, str) and ("," in item or "\n" in item) else [item])
        return [item for item in out if item not in (None, "")]
    return [value]


def ref(item: Any) -> Any:
    """What Flow Production Tracking takes in a filter: {type, id} for an entity, the value itself otherwise."""
    if is_entity(item):
        return {"type": item["type"], "id": item["id"]}
    return item


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(:\d{2})?$")


def as_date_time(value: Any) -> Any:
    """A date as Flow Production Tracking's date_time filters take it: "2026-12-07" -> "2026-12-07T00:00:00Z" (UTC)."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if _DATE.match(text):
        return f"{text}T00:00:00Z"
    match = _DATE_TIME.match(text)
    if match:
        return f"{match.group(1)}T{match.group(2)}{match.group(3) or ':00'}Z"
    return value


def pending_items(items: list[Any]) -> list[Any]:
    return [item for item in items if is_pending(item)]


def match_filter(field: str, operator: str, items: list[Any], *, date_time: bool = False) -> list[Any]:
    """The filter row for these items. `in`/`not_in` take the list; anything else takes one value.

    `date_time`: the field is a date_time, so plain dates become the UTC timestamps Flow Production Tracking insists on.
    """
    if date_time:
        items = [as_date_time(i) for i in items]
    if operator in LISTY:
        return [field, operator, [ref(i) for i in items]]
    if operator == "in_last":
        if len(items) == 2 and isinstance(items[1], str) and str(items[0]).lstrip("-").isdigit():
            return [field, operator, [int(items[0]), items[1].upper()]]
        if len(items) == 1 and isinstance(items[0], str) and len(items[0].split()) == 2:
            number, unit = items[0].split()
            return [field, operator, [int(number), unit.upper()]]
        msg = f'{operator} takes a number and a unit, e.g. "1 DAY" or [7, "DAY"].'
        raise ValueError(msg)
    if len(items) != 1:
        msg = f'match_operator {operator} takes one value but match has {len(items)}. Use "in" for a list.'
        raise ValueError(msg)
    return [field, operator, ref(items[0])]


def _key(value: Any) -> Any:
    if is_entity(value):
        return (str(value["type"]), value["id"])
    if isinstance(value, Mapping):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def keys_of(value: Any) -> list[Any]:
    """The match keys a record's field value gives: one per linked entity on a multi-entity field."""
    if isinstance(value, list | tuple):
        return [_key(v) for v in value]
    return [] if value is None else [_key(value)]


def attach(
    items: list[Any], rows: list[dict[str, Any]], field: str, entity_type: str, per_match: str
) -> tuple[list[Any], list[dict[str, Any]]]:
    """(the wired items with their rows attached, the rows to output).

    Rows are grouped by the match key their `field` gives. `latest` keeps the first row per item (rows come in the
    Find's order) and outputs only those rows, in the order of the wired items.
    """
    groups: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        for key in keys_of(row.get(field)):
            groups.setdefault(key, []).append(row)
    matched: list[Any] = []
    kept: list[dict[str, Any]] = []
    for item in items:
        found = groups.get(_key(item), [])
        base = dict(item) if isinstance(item, Mapping) else {"value": item}
        if per_match == "latest":
            first = found[0] if found else None
            base[entity_type] = first
            if first is not None and all(first is not k for k in kept):
                kept.append(first)
        else:
            base[entity_type] = found
        base[f"{entity_type}_count"] = len(found)
        matched.append(base)
    return matched, (kept if per_match == "latest" else rows)
