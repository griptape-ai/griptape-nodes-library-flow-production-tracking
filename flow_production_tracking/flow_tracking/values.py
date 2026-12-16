"""Flow Production Tracking values in and out of nodes: entity dicts, typed "Type:id" text, lists, previews."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from flow_tracking._kit.models import FieldKind, FieldSpec
from flow_tracking._kit.pending import is_pending, pending_node

_TYPED = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s*[:#]\s*(\d+)\s*$")


def as_list(value: Any) -> list[Any]:
    """None and "" are nothing; a list stays a list; anything else is a list of one."""
    if value is None or value == "" or value == []:
        return []
    if isinstance(value, list | tuple):
        return list(value)
    return [value]


def parse_json_text(value: Any) -> Any:
    """Text that looks like JSON (a wired string, a pasted list) becomes the value it spells."""
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def to_entity(value: Any, link_types: Iterable[str] = ()) -> Any:
    """An entity value as Flow Production Tracking takes it: {"type", "id"} (plus name), or a pending entity untouched.

    Takes an entity dict (from Find or Create), "Shot:1162" text, or a bare id when the field links to one type.
    Anything else is returned as is, so Flow Production Tracking reports it.
    """
    value = parse_json_text(value)
    if is_pending(value):
        return dict(value)
    if isinstance(value, Mapping) and "type" in value and "id" in value:
        out = {"type": value["type"], "id": value["id"]}
        name = value.get("name") or value.get("code")
        if name:
            out["name"] = name
        return out
    types = list(link_types)
    if isinstance(value, str):
        match = _TYPED.match(value)
        if match:
            return {"type": match.group(1), "id": int(match.group(2))}
        if value.strip().isdigit() and len(types) == 1:
            return {"type": types[0], "id": int(value.strip())}
    if isinstance(value, int) and not isinstance(value, bool) and len(types) == 1:
        return {"type": types[0], "id": value}
    return value


def entity_ref(value: Any) -> dict[str, Any]:
    """Just {type, id} for a call."""
    return {"type": value["type"], "id": value["id"]}


def is_entity(value: Any) -> bool:
    return isinstance(value, Mapping) and "type" in value and "id" in value


def label(entity: Any) -> str:
    """ "SH010 (Shot 1162)", "Shot 1162", or "the Note Flow Create:1 will make"."""
    if is_pending(entity):
        node = pending_node(entity) or "an upstream node"
        name = entity.get("name")
        return f"the new {entity.get('type', 'entity')}{f' {name}' if name else ''} from {node}"
    if is_entity(entity):
        name = entity.get("name") or entity.get("code") or entity.get("content")
        base = f"{entity['type']} {entity['id']}"
        return f"{name} ({base})" if name else base
    return repr(entity)


def short(value: Any, limit: int = 80) -> str:
    """A value for a one-line preview."""
    if is_entity(value) or is_pending(value):
        text = label(value)
    elif isinstance(value, list) and value and all(is_entity(v) or is_pending(v) for v in value):
        text = f"[{len(value)}: {', '.join(label(v) for v in value[:3])}{', ...' if len(value) > 3 else ''}]"
    else:
        text = json.dumps(value, default=str)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def call_text(name: str, *args: Any, **kwargs: Any) -> str:
    """'sg.create("Shot", {...})' for the calls preview."""
    parts = [json.dumps(a, default=str) for a in args]
    parts += [f"{k}={json.dumps(v, default=str)}" for k, v in kwargs.items() if v not in (None, False, [], {})]
    return f"{name}({', '.join(parts)})"


def coerce(value: Any, spec: FieldSpec | None) -> Any:
    """A parameter's value as Flow Production Tracking takes it for this field."""
    if spec is None:
        return parse_json_text(value)
    if spec.kind is FieldKind.LINK:
        return None if value in (None, "") else to_entity(value, spec.link_types)
    if spec.kind is FieldKind.MULTILINK:
        return [to_entity(v, spec.link_types) for v in as_list(parse_json_text(value))]
    if spec.kind is FieldKind.MULTICHOICE:
        value = parse_json_text(value)
        if isinstance(value, str):
            return [p.strip() for p in value.split(",") if p.strip()]
        return as_list(value)
    if spec.kind is FieldKind.JSON:
        return parse_json_text(value)
    if spec.kind in (FieldKind.NUMBER, FieldKind.FLOAT) and isinstance(value, str):
        # Numbers often arrive as text (a CSV column, a text input): send the number Flow Production Tracking expects.
        text = value.strip()
        try:
            return int(text) if spec.kind is FieldKind.NUMBER else float(text)
        except ValueError:
            return value
    return value


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"
