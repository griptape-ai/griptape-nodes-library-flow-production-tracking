"""Flow Production Tracking's schema in the kit's words: data types to field kinds, the operator table, and the on-disk cache.

Nothing here calls Flow Production Tracking while you edit except the load buttons, which call `load_entity_types` (Session) and
`load_fields` (Find, Create, Update). Both write the on-disk cache, so every node on the same site, project and type
shares one load, and a reopened workflow has its fields back without a call.

Cache layout: `<cache dir>/<site>/<project id or "site">/entity_types.json` and `.../fields/<EntityType>.json`.
The cache dir is `$FLOW_NODES_CACHE_DIR`, else `~/.cache/griptape-nodes-flow-production-tracking`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flow_tracking._kit.models import Choice, EntityTypeSpec, FieldKind, FieldSpec

CACHE_ENV = "FLOW_NODES_CACHE_DIR"

#: Flow Production Tracking `data_type` -> the kit's field kind.
KINDS: dict[str, FieldKind] = {
    "text": FieldKind.TEXT,
    "color": FieldKind.TEXT,
    "entity_type": FieldKind.TEXT,
    "uuid": FieldKind.TEXT,
    "password": FieldKind.TEXT,
    "number": FieldKind.NUMBER,
    "duration": FieldKind.NUMBER,
    "timecode": FieldKind.NUMBER,
    "float": FieldKind.FLOAT,
    "percent": FieldKind.FLOAT,
    "checkbox": FieldKind.BOOL,
    "date": FieldKind.DATE,
    "date_time": FieldKind.DATETIME,
    "list": FieldKind.CHOICE,
    "status_list": FieldKind.CHOICE,
    "tag_list": FieldKind.MULTICHOICE,
    "entity": FieldKind.LINK,
    "multi_entity": FieldKind.MULTILINK,
    "url": FieldKind.FILE,
    "image": FieldKind.FILE,
    "serializable": FieldKind.JSON,
    "jsonb": FieldKind.JSON,
    "summary": FieldKind.READONLY,
    "pivot_column": FieldKind.READONLY,
    "calculated": FieldKind.READONLY,
}

_TEXT = ["is", "is_not", "contains", "not_contains", "starts_with", "ends_with", "in", "not_in"]
_NUMBER = ["is", "is_not", "less_than", "greater_than", "between", "not_between", "in", "not_in"]
_DATE = [
    "is",
    "is_not",
    "greater_than",
    "less_than",
    "between",
    "not_between",
    "in_last",
    "not_in_last",
    "in_next",
    "not_in_next",
    "in_calendar_day",
    "in_calendar_week",
    "in_calendar_month",
]
_ENTITY = ["is", "is_not", "in", "not_in", "type_is", "type_is_not", "name_contains", "name_not_contains", "name_is"]

#: The Flow Production Tracking operator table, per `data_type` (the single source; the widget gets it via ui_options).
#: "*" is for dot paths (`sg_sequence.Sequence.code`) and fields that aren't loaded.
OPERATORS: dict[str, list[str]] = {
    "text": _TEXT,
    "color": ["is", "is_not", "in", "not_in"],
    "entity_type": ["is", "is_not", "in", "not_in"],
    "uuid": ["is", "is_not", "in", "not_in"],
    "number": _NUMBER,
    "duration": _NUMBER,
    "timecode": _NUMBER,
    "float": _NUMBER,
    "percent": _NUMBER,
    "checkbox": ["is", "is_not"],
    "date": _DATE,
    "date_time": _DATE,
    "list": ["is", "is_not", "in", "not_in"],
    "status_list": ["is", "is_not", "in", "not_in"],
    "tag_list": ["is", "is_not", "name_contains", "name_not_contains", "name_id"],
    "entity": _ENTITY,
    "multi_entity": _ENTITY,
    "url": ["is", "is_not"],
    "image": ["is", "is_not"],
    "summary": ["is", "is_not", "less_than", "greater_than"],
    "*": [
        "is",
        "is_not",
        "contains",
        "not_contains",
        "starts_with",
        "ends_with",
        "less_than",
        "greater_than",
        "between",
        "not_between",
        "in",
        "not_in",
        "in_last",
        "not_in_last",
        "in_next",
        "not_in_next",
        "in_calendar_day",
        "in_calendar_week",
        "in_calendar_month",
        "type_is",
        "type_is_not",
        "name_contains",
        "name_not_contains",
        "name_is",
    ],
}

#: The field that names a record, by entity type; otherwise the first of NAME_CANDIDATES the type has.
NAME_FIELDS = {"Task": "content", "Note": "subject", "Attachment": "this_file", "Reply": "content"}
NAME_CANDIDATES = ("code", "name", "content", "title", "subject")


def kind_of(data_type: str) -> FieldKind:
    """The kit's kind for a Flow Production Tracking data type. Types the table doesn't know edit as text."""
    return KINDS.get(data_type, FieldKind.TEXT)


def _value(prop: Any, default: Any = None) -> Any:
    return prop.get("value", default) if isinstance(prop, Mapping) else default


def field_spec(code: str, raw: Mapping[str, Any]) -> FieldSpec:
    """One field from `schema_field_read`, as a kit FieldSpec."""
    data_type = str(_value(raw.get("data_type"), "text") or "text")
    props = raw.get("properties") or {}
    valid = _value(props.get("valid_values")) or []
    display = _value(props.get("display_values")) or {}
    hidden = set(_value(props.get("hidden_values")) or [])
    choices = [Choice(value=str(v), label=str(display.get(v, v))) for v in valid if v not in hidden]
    kind = kind_of(data_type)
    return FieldSpec(
        code=code,
        label=str(_value(raw.get("name"), code) or code),
        native_type=data_type,
        kind=kind,
        choices=choices,
        link_types=[str(t) for t in (_value(props.get("valid_types")) or [])],
        required=bool(_value(raw.get("mandatory"), False)),
        editable=bool(_value(raw.get("editable"), True)) and kind is not FieldKind.READONLY,
        default=_value(props.get("default_value")),
    )


NAMED_BY_NAME = frozenset({"Project", "HumanUser", "ApiUser", "Step", "Department", "Group", "Tag"})


def guess_name_field(entity_type: str) -> str:
    """The name field before a type is loaded: Task content, Note subject, Project name, else code."""
    return NAME_FIELDS.get(entity_type) or ("name" if entity_type in NAMED_BY_NAME else "code")


def name_field(entity_type: str, codes: Any) -> str:
    codes = set(codes)
    if entity_type in NAME_FIELDS and NAME_FIELDS[entity_type] in codes:
        return NAME_FIELDS[entity_type]
    return next((c for c in NAME_CANDIDATES if c in codes), "code")


def entity_type_spec(entity_type: str, raw_fields: Mapping[str, Any], label: str = "") -> EntityTypeSpec:
    """`schema_field_read(entity_type, project_entity=)` as an EntityTypeSpec. Fields the project hides are left out."""
    fields = {}
    for code, raw in sorted(raw_fields.items()):
        if not isinstance(raw, Mapping):
            continue
        if _value(raw.get("visible"), True) is False:
            continue
        fields[code] = field_spec(code, raw)
    return EntityTypeSpec(
        code=entity_type, label=label or entity_type, fields=fields, name_field=name_field(entity_type, fields)
    )


def entity_types(raw: Mapping[str, Any]) -> dict[str, str]:
    """`schema_entity_read(project_entity=)` -> {entity type: display name} for the types the project shows."""
    out = {}
    for code, info in sorted(raw.items()):
        if not isinstance(info, Mapping) or _value(info.get("visible"), True) is False:
            continue
        out[code] = str(_value(info.get("name"), code) or code)
    return out


def type_label(code: str, display: str) -> str:
    """How a type shows in dropdowns: "Shot", or "Set (CustomEntity01)" for a renamed custom entity."""
    return code if not display or display == code else f"{display} ({code})"


def type_code(label: Any) -> str:
    """Back from a dropdown label (or a typed code) to the entity type code."""
    text = str(label or "").strip()
    match = re.match(r"^.*\(([A-Za-z0-9_]+)\)$", text)
    return match.group(1) if match else text


# ---- the cache -----------------------------------------------------------------------------------------------------


def cache_dir() -> Path:
    return Path(os.environ.get(CACHE_ENV) or Path.home() / ".cache" / "griptape-nodes-flow-production-tracking")


def _safe(part: Any) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(part)).strip("._") or "_"


def _project_dir(site: str, project_id: Any) -> Path:
    return cache_dir() / _safe(site) / (_safe(project_id) if project_id not in (None, "") else "site")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, default=str)
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def fields_path(site: str, project_id: Any, entity_type: str) -> Path:
    return _project_dir(site, project_id) / "fields" / f"{_safe(entity_type)}.json"


def cached_fields(site: str, project_id: Any, entity_type: str) -> tuple[EntityTypeSpec | None, str]:
    """(the cached type, when it was loaded as ISO text), or (None, "") when nobody has loaded it."""
    if not site or not entity_type:
        return None, ""
    data = _read_json(fields_path(site, project_id, entity_type))
    if not isinstance(data, dict) or "spec" not in data:
        return None, ""
    try:
        return EntityTypeSpec.model_validate(data["spec"]), str(data.get("loaded_at") or "")
    except ValueError:
        return None, ""


def load_fields(
    sg: Any, site: str, project: Mapping[str, Any] | None, entity_type: str, label: str = ""
) -> EntityTypeSpec:
    """`sg.schema_field_read(entity_type, project_entity=project)`, cached on disk for every node that needs it."""
    project_entity = {"type": "Project", "id": project["id"]} if project and project.get("id") else None
    raw = sg.schema_field_read(entity_type, project_entity=project_entity) or {}
    return load_fields_from(raw, site, project, entity_type, label)


def load_fields_from(
    raw: Mapping[str, Any], site: str, project: Mapping[str, Any] | None, entity_type: str, label: str = ""
) -> EntityTypeSpec:
    """A `schema_field_read` result someone already has, into the cache."""
    project_entity = {"type": "Project", "id": project["id"]} if project and project.get("id") else None
    spec = entity_type_spec(entity_type, raw, label)
    _write_json(
        fields_path(site, project_entity and project_entity["id"], entity_type),
        {"loaded_at": datetime.now(UTC).isoformat(), "spec": spec.model_dump(mode="json")},
    )
    return spec


def cached_entity_types(site: str, project_id: Any) -> dict[str, str]:
    data = _read_json(_project_dir(site, project_id) / "entity_types.json")
    return dict(data.get("types") or {}) if isinstance(data, dict) else {}


def load_entity_types(sg: Any, site: str, project: Mapping[str, Any] | None) -> dict[str, str]:
    """`sg.schema_entity_read(project_entity=project)`: the project's types with their display names, cached."""
    project_entity = {"type": "Project", "id": project["id"]} if project and project.get("id") else None
    types = entity_types(sg.schema_entity_read(project_entity=project_entity) or {})
    _write_json(
        _project_dir(site, project_entity and project_entity["id"]) / "entity_types.json",
        {"loaded_at": datetime.now(UTC).isoformat(), "types": types},
    )
    return types


def ago(iso: str, now: datetime | None = None) -> str:
    """ "2 min ago" for a cache footer."""
    try:
        then = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    seconds = max(int(((now or datetime.now(UTC)) - then).total_seconds()), 0)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} days ago"
