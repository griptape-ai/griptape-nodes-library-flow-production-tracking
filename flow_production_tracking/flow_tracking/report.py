"""Flow Report: records from Find (or Create) as one HTML dashboard page, plus a short markdown summary.

Read-only. It never calls Flow Production Tracking: it shapes the records it's given into the kit's dashboard (`flow_tracking._kit.dashboard`)
and writes the page into the project's outputs, at `reports/<file_name>.html`. The page works offline: thumbnails are
downloaded and embedded as data URIs, because Flow Production Tracking's thumbnail URLs are signed and expire.

Statuses are coloured by state, not by code. `state_map` maps each status code onto one of the kit's five states
(done, active, review, waiting, hold); the page always shows Flow Production Tracking's own label beside the colour.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.request
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from flow_tracking import base
from flow_tracking._kit.dashboard import STATES, Dashboard, StateMap
from flow_tracking._kit.dashboard import write as write_dashboard
from flow_tracking._kit.pending import is_pending
from flow_tracking.base import FlowNode
from flow_tracking.values import is_entity, plural
from griptape_nodes.exe_types.core_types import Parameter, ParameterMode
from griptape_nodes.exe_types.param_types.parameter_bool import ParameterBool
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.exe_types.param_types.parameter_string import ParameterString
from griptape_nodes.traits.multi_options import MultiOptions

LAYOUTS = ("table", "status by group", "both")
REPORTS = "reports"
MAX_THUMBNAIL_BYTES = 2_000_000
MAX_TABLE_ROWS = 500
MAX_MARKDOWN_ROWS = 25

#: A Flow Production Tracking site's usual status codes, by state. Sites add their own: set state_map.
DEFAULT_STATE_MAP: dict[str, str] = {
    "fin": "done",
    "apr": "done",
    "cmpt": "done",
    "dlvr": "done",
    "clsd": "done",
    "ip": "active",
    "wip": "active",
    "opn": "active",
    "rev": "review",
    "pndrev": "review",
    "vwd": "review",
    "cbb": "review",
    "wtg": "waiting",
    "rdy": "waiting",
    "na": "waiting",
    "hld": "hold",
    "blk": "hold",
    "omt": "hold",
}

#: Display names for the common codes, used when a status has no label of its own in the data.
STATUS_LABELS: dict[str, str] = {
    "fin": "Final",
    "apr": "Approved",
    "cmpt": "Complete",
    "dlvr": "Delivered",
    "clsd": "Closed",
    "ip": "In Progress",
    "wip": "Work in Progress",
    "opn": "Open",
    "rev": "Pending Review",
    "pndrev": "Pending Review",
    "vwd": "Viewed",
    "cbb": "Could Be Better",
    "wtg": "Waiting to Start",
    "rdy": "Ready to Start",
    "na": "N/A",
    "hld": "On Hold",
    "blk": "Blocking",
    "omt": "Omit",
}

STATE_TILES = (("active", "In progress"), ("review", "In review"), ("hold", "On hold"), ("done", "Done"))
NAME_KEYS = ("code", "content", "name", "subject", "title")
DATE_HINTS = ("_at", "date", "due")


# ---- reading values out of records ---------------------------------------------------------------------------------


def value_of(row: Any, path: str) -> Any:
    """A field from a record: a key as Flow Production Tracking returns it ("entity.Shot.sg_sequence"), or a path into nested dicts
    ("Version.image" on a Task that a Find's matched output joined a Version onto)."""
    if not path or not isinstance(row, Mapping):
        return None
    if path in row:
        return row[path]
    head, _, rest = path.partition(".")
    while rest:
        if head in row:
            value = row[head]
            if isinstance(value, Mapping):
                return value_of(value, rest)
            return None
        more, _, rest = rest.partition(".")
        head = f"{head}.{more}"
    return row.get(head)


def name_of(row: Any) -> str:
    if not isinstance(row, Mapping):
        return "" if row is None else str(row)
    for key in ("name", *NAME_KEYS):
        value = row.get(key)
        if isinstance(value, str | int) and value != "":
            return str(value)
    if row.get("value") not in (None, "") and not row.get("type"):
        return str(row["value"])
    if row.get("type") and row.get("id") is not None:
        return f"{row['type']} {row['id']}"
    return ""


def text_of(value: Any) -> str:
    """A field value as text for a cell: entity names, lists joined, pending records marked new."""
    if value is None:
        return ""
    if is_pending(value):
        return f"{name_of(value) or value.get('type', 'record')} (new)"
    if is_entity(value) or isinstance(value, Mapping):
        return name_of(value)
    if isinstance(value, list | tuple):
        return ", ".join(t for t in (text_of(v) for v in value) if t)
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def parse_when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


_AS = re.compile(r"^(.*\S)\s+as\s+(\S.*)$", re.IGNORECASE)


def parse_label(text: str) -> tuple[str, str]:
    """ "entity.Shot.sg_sequence as Sequence" -> (path, "Sequence"). No "as": (path, "")."""
    match = _AS.match(text.strip())
    return (match.group(1).strip(), match.group(2).strip()) if match else (text.strip(), "")


def hours_of(value: Any) -> float:
    try:
        hours = float(value)
    except (TypeError, ValueError):
        return 24.0
    return hours if hours > 0 else 24.0


def recent_label(recent_hours: Any) -> str:
    hours = hours_of(recent_hours)
    text = str(int(hours)) if hours.is_integer() else f"{hours:g}"
    return f"Updated in the last {text} hours" if hours != 1 else "Updated in the last hour"


def join_related(rows: list[Mapping[str, Any]], related: list[Any] | None, key: str) -> list[dict[str, Any]]:
    """Each row with `related`: the first related record whose `key` points at the row (its id, or its name, so
    cut list rows join onto the shots made from them).

    `key` is a field or path on the related records: `sg_task` (an entity: its type and id are compared, since ids
    are only unique per type), `entity.Shot.id` (a plain value: compared with the row's id).
    Read the joined record with `related.<field>` in columns and thumbnail_field.
    """
    if not related or not key:
        return [dict(r) for r in rows]
    by_entity: dict[tuple[str, str], Any] = {}  # entity refs with a type: (type, id)
    by_key: dict[str, Any] = {}  # plain values, and refs without a type: the row's id, else its name
    for item in related:
        if not isinstance(item, Mapping):
            continue
        target = value_of(item, key)
        if isinstance(target, Mapping):
            if target.get("type") and target.get("id") is not None:
                by_entity.setdefault((str(target["type"]), str(target["id"])), item)
                continue
            target = target.get("id")
        if target is not None:
            by_key.setdefault(str(target), item)
    out = []
    for row in rows:
        found = None
        if row.get("id") is not None:
            if row.get("type"):
                found = by_entity.get((str(row["type"]), str(row["id"])))
            if found is None:
                found = by_key.get(str(row["id"]))
        out.append({**row, "related": found if found is not None else by_key.get(name_of(row))})
    return out


def tiles_in(value: Any) -> list[dict[str, Any]]:
    """Tiles given to the Report: dicts with label and value (optional state, note, delta), as a list or JSON."""
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else []
    out = []
    for tile in value or []:
        if isinstance(tile, Mapping) and "label" in tile and "value" in tile:
            out.append({k: tile[k] for k in ("label", "value", "state", "note", "delta") if tile.get(k) is not None})
    return out


def parse_state_map(value: Any) -> dict[str, str]:
    """state_map as typed or wired: a dict, or JSON text. Empty: the Flow Production Tracking defaults."""
    if value in (None, "", {}):
        return dict(DEFAULT_STATE_MAP)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as e:
            msg = f'state_map must be JSON like {{"fin": "done", "ip": "active"}}: {e.msg}.'
            raise ValueError(msg) from e
    if not isinstance(value, Mapping):
        msg = "state_map must map status codes to done, active, review, waiting or hold."
        raise ValueError(msg)
    bad = sorted({str(v) for v in value.values()} - set(STATES))
    if bad:
        msg = f"state_map uses unknown state(s) {', '.join(bad)}: use {', '.join(STATES)}."
        raise ValueError(msg)
    return {str(k): str(v) for k, v in value.items()}


def column_kind(key: str, status_field: str, thumbnail_field: str, sample: Any) -> str:
    if key == thumbnail_field:
        return "thumbnail"
    if key == status_field:
        return "status"
    if isinstance(sample, bool):
        return "text"
    if isinstance(sample, int | float):
        return "number"
    if any(h in key.rsplit(".", 1)[-1] for h in DATE_HINTS):
        return "date"
    return "text"


def default_columns(rows: list[Any], group_by: str, status_field: str) -> list[str]:
    keys: list[str] = []
    for row in rows[:20]:
        if isinstance(row, Mapping):
            keys += [k for k in row if k not in keys]
    name = next((k for k in NAME_KEYS if k in keys), "")
    rest = [k for k in keys if k not in ("type", "id", "project", "pending", name, group_by, status_field)]
    picked = [k for k in (group_by, name, status_field) if k and k in keys] + rest
    return list(dict.fromkeys(picked))[:8]


# ---- thumbnails ----------------------------------------------------------------------------------------------------


def fetch(url: str) -> tuple[bytes, str]:
    """(bytes, content type) of a thumbnail URL. Tests replace this."""
    request = urllib.request.Request(url, headers={"User-Agent": "griptape-nodes-flow-production-tracking"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - http(s) only, checked by caller
        data = response.read(MAX_THUMBNAIL_BYTES + 1)
        return data, response.headers.get_content_type() or "image/jpeg"


def image_kind(data: bytes) -> str | None:
    """The image type of `data` from its first bytes (PNG, JPEG, GIF or WebP), else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def read_local(location: str) -> tuple[bytes, str]:
    """(bytes, image type) of a thumbnail file in the project's outputs, where Flow Files saves downloads.

    Record values are untrusted, so nothing outside the outputs folder is read (symlinks and ".." are resolved
    first), and the file must start like a real image. Anything else gives (b"", "").
    """
    root = base.OUTPUTS().resolve()
    path = Path(location.removeprefix("file://")).expanduser().resolve()
    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > MAX_THUMBNAIL_BYTES:
        return b"", ""
    data = path.read_bytes()
    kind = image_kind(data)
    return (data, kind) if kind else (b"", "")


def data_uri(location: Any, cache: dict[str, str | None]) -> str | None:
    """A thumbnail as a data URI, downloaded once per URL. None when there's none or it can't be read."""
    if isinstance(location, Mapping):
        location = location.get("url") or location.get("path") or location.get("value")
    location = getattr(location, "value", location)
    if not isinstance(location, str) or not location:
        return None
    if location.startswith("data:image/"):
        return location
    if location in cache:
        return cache[location]
    uri = None
    try:
        if location.startswith(("http://", "https://")):
            data, kind = fetch(location)
        else:
            data, kind = read_local(location)
        if data and len(data) <= MAX_THUMBNAIL_BYTES and kind.startswith("image/"):
            uri = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
    except Exception:  # noqa: BLE001 - a missing thumbnail leaves the cell empty, it doesn't stop the report
        uri = None
    cache[location] = uri
    return uri


def safe_file_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return stem.removesuffix(".html")


# ---- building the dashboard ----------------------------------------------------------------------------------------


def build(  # noqa: PLR0913, PLR0915
    rows: list[Any],
    *,
    title: str,
    subtitle: str = "",
    summary: str = "",
    layout: str = "both",
    group_by: str = "",
    status_field: str = "sg_status_list",
    state_map: Mapping[str, str] | None = None,
    columns: list[str] | None = None,
    thumbnail_field: str = "",
    hold_list: bool = True,
    recent_field: str = "",
    recent_hours: float = 24,
    related: list[Any] | None = None,
    related_key: str = "",
    noun: str = "",
    given_tiles: list[Any] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """(dashboard data for flow_tracking._kit.dashboard, short markdown). Pure apart from downloading thumbnails.

    group_by and each column take "path as Label" to name them on the page.
    """
    group_by, group_name = parse_label(group_by)
    labels: dict[str, str] = {}
    parsed_columns = []
    for column in columns or []:
        path, name = parse_label(str(column))
        parsed_columns.append(path)
        if name:
            labels[path] = name
    columns = parsed_columns
    if layout not in LAYOUTS:
        msg = f"layout must be one of {', '.join(LAYOUTS)}, got {layout!r}."
        raise ValueError(msg)
    states = StateMap(state_map or DEFAULT_STATE_MAP, default="waiting")
    rows = join_related([r for r in rows if isinstance(r, Mapping)], related, related_key)
    entity_type = next((str(r["type"]) for r in rows if r.get("type")), "")
    noun = noun.strip() or entity_type or "record"
    pending = sum(1 for r in rows if is_pending(r))
    now = now or datetime.now(UTC)

    def status_of(row: Mapping[str, Any]) -> tuple[str, str]:
        code = value_of(row, status_field) if status_field else None
        code = "" if code is None else str(code)
        return code, STATUS_LABELS.get(code, code or "—")

    def group_of(row: Mapping[str, Any]) -> str:
        if not group_by:
            return "All"
        return text_of(value_of(row, group_by)) or "(none)"

    def title_of(row: Mapping[str, Any]) -> str:
        link = row.get("entity")
        name = name_of(row)
        link_name = text_of(link) if isinstance(link, Mapping) else ""
        return f"{link_name} · {name}" if link_name and link_name != name else name

    codes = [status_of(r)[0] for r in rows]
    counts = Counter(states.state(c) for c in codes) if status_field else Counter()
    tiles: list[dict[str, Any]] = [{"label": f"{noun}s" if len(rows) != 1 else noun, "value": len(rows)}]
    if status_field:
        for state, label in STATE_TILES:
            tiles.append({"label": label, "value": counts.get(state, 0), "state": state})

    recent: list[Mapping[str, Any]] = []
    if recent_field:
        since = now - timedelta(hours=hours_of(recent_hours))
        recent = [r for r in rows if (when := parse_when(value_of(r, recent_field))) and when >= since]
        recent.sort(key=lambda r: parse_when(value_of(r, recent_field)) or now, reverse=True)
        tiles.append({"label": recent_label(recent_hours), "value": len(recent)})
    custom_tiles = [t for t in tiles_in(given_tiles) if t]
    if custom_tiles:
        tiles = custom_tiles

    sections: list[dict[str, Any]] = []
    md_table: list[str] = []
    if summary and summary.strip():
        sections.append({"type": "markdown", "title": "Summary", "text": summary.strip()})

    groups: dict[str, list[str]] = {}
    for row, code in zip(rows, codes, strict=True):
        groups.setdefault(group_of(row), []).append(code)
    group_label = group_name or (
        group_by.rsplit(".", 1)[-1].removeprefix("sg_").replace("_", " ").title() if group_by else "Group"
    )
    if layout in ("status by group", "both") and status_field:
        sections.append(
            {
                "type": "status_bars",
                "title": f"{noun}s by {group_label.lower()}" if group_by else f"{noun}s by state",
                "group_label": group_label,
                "rows": [{"label": g, "counts": states.counts(c)} for g, c in sorted(groups.items())],
            }
        )

    if layout in ("table", "both"):
        keys = list(columns or []) or default_columns(rows, group_by, status_field)
        if thumbnail_field:
            keys = [thumbnail_field, *[k for k in keys if k != thumbnail_field]]
        cache: dict[str, str | None] = {}
        table_rows = []
        for row in rows[:MAX_TABLE_ROWS]:
            cells: dict[str, Any] = {}
            for i, key in enumerate(keys):
                cell = f"c{i}"
                value = value_of(row, key)
                if key == thumbnail_field:
                    cells[cell] = data_uri(value, cache)
                elif key == status_field:
                    code, label = status_of(row)
                    cells[cell] = states.status(code, label).model_dump(exclude_none=True)
                elif isinstance(value, int | float) and not isinstance(value, bool):
                    cells[cell] = value
                else:
                    cells[cell] = text_of(value)
            table_rows.append(cells)
        sample = rows[0] if rows else {}
        table_columns = [
            {
                "key": f"c{i}",
                "label": "" if key == thumbnail_field else labels.get(key) or header(key),
                "kind": column_kind(key, status_field, thumbnail_field, value_of(sample, key)),
            }
            for i, key in enumerate(keys)
        ]
        md_keys = [(i, k) for i, k in enumerate(keys) if k != thumbnail_field]
        md_table = [
            "| " + " | ".join(labels.get(k) or header(k) for _, k in md_keys) + " |",
            "|" + "---|" * len(md_keys),
        ]
        for cells in table_rows[:MAX_MARKDOWN_ROWS]:
            values = []
            for i, _ in md_keys:
                cell = cells.get(f"c{i}")
                text = cell.get("label", "") if isinstance(cell, dict) else ("" if cell is None else str(cell))
                values.append(text.replace("|", "/"))
            md_table.append("| " + " | ".join(values) + " |")
        if len(table_rows) > MAX_MARKDOWN_ROWS:
            md_table.append(f"\n{len(table_rows) - MAX_MARKDOWN_ROWS} more on the page.")
        more = f" Showing the first {MAX_TABLE_ROWS}." if len(rows) > MAX_TABLE_ROWS else ""
        sections.append(
            {
                "type": "table",
                "title": f"{noun}s",
                "note": f"{plural(len(rows), noun)}.{more}",
                "columns": table_columns,
                "rows": table_rows,
                "empty": f"No {noun}s.",
            }
        )

    held = [r for r, c in zip(rows, codes, strict=True) if status_field and states.state(c) == "hold"]
    if hold_list and status_field:
        sections.append(
            {
                "type": "list",
                "title": "On hold",
                "items": [
                    {
                        "title": title_of(r),
                        "detail": group_of(r) if group_by else "",
                        "meta": text_of(r.get("task_assignees") or r.get("updated_at") or ""),
                        "status": states.status(*status_of(r)).model_dump(exclude_none=True),
                    }
                    for r in held
                ],
                "empty": "Nothing on hold.",
            }
        )
    if recent_field:
        sections.append(
            {
                "type": "list",
                "title": recent_label(recent_hours),
                "items": [
                    {
                        "title": title_of(r),
                        "detail": group_of(r) if group_by else "",
                        "meta": text_of(value_of(r, recent_field)),
                        **(
                            {"status": states.status(*status_of(r)).model_dump(exclude_none=True)}
                            if status_field
                            else {}
                        ),
                    }
                    for r in recent[:50]
                ],
                "empty": "Nothing changed.",
            }
        )

    project = next((text_of(r.get("project")) for r in rows if isinstance(r.get("project"), Mapping)), "")
    footer = "Flow Report · read-only, built from the records wired into it."
    if pending:
        footer = (
            f"{plural(pending, 'record')} not made yet (the write node is on dry run). "
            "Switch it to execute to make them. " + footer
        )
    data = {
        "title": title or "Flow Production Tracking report",
        "subtitle": subtitle,
        "tracker": "Flow Production Tracking",
        "project": project,
        "tiles": tiles,
        "sections": sections,
        "footer": footer,
    }
    Dashboard.model_validate(data)
    markdown = to_markdown(
        {**data, "custom_tiles": bool(custom_tiles)},
        groups,
        states,
        held,
        recent,
        title_of,
        group_of,
        noun,
        len(rows),
        pending,
        recent_field,
        recent_hours,
    )
    if md_table and rows:
        markdown += "\n\n" + "\n".join(md_table)
    return data, markdown


HEADERS = {"sg_status_list": "Status", "entity": "Link", "sg_sequence": "Sequence", "task_assignees": "Assigned to"}


def header(key: str) -> str:
    last = key.rsplit(".", 1)[-1]
    if key in HEADERS:
        return HEADERS[key]
    if key.startswith("related."):
        return f"Latest {header(key.removeprefix('related.')).lower()}"
    if "." in key and last in HEADERS:
        return HEADERS[last] if last != "sg_status_list" else f"{key.split('.', 1)[0]} status"
    if key.endswith("_count"):
        return key.removesuffix("_count").replace(".", " ") + " count"
    if "." in key and last in ("code", "name", "content", "image"):
        return key.split(".", 1)[0]
    return last.removeprefix("sg_").replace("_", " ").strip().capitalize() or key


def to_markdown(  # noqa: PLR0913
    data: Mapping[str, Any],
    groups: Mapping[str, list[str]],
    states: StateMap,
    held: list[Mapping[str, Any]],
    recent: list[Mapping[str, Any]],
    title_of: Any,
    group_of: Any,
    noun: str,
    total: int,
    pending: int,
    recent_field: str,
    recent_hours: float,
) -> str:
    """A short text version for DisplayTextAsMarkdown, or for an agent to summarise."""
    lines = [f"## {data['title']}", ""]
    if data.get("subtitle"):
        lines += [str(data["subtitle"]), ""]
    summary = next((s["text"] for s in data["sections"] if s["type"] == "markdown"), "")
    if summary:
        lines += [summary, ""]
    shown = data["tiles"] if data.get("custom_tiles") else data["tiles"][1:]
    tiles = ", ".join(f"{t['label'].lower()}: {t['value']}" for t in shown)
    lines.append(f"{plural(total, noun)}{f' ({tiles})' if tiles else ''}.")
    if pending:
        lines.append(f"{plural(pending, 'record')} not made yet: the write node is on dry run.")
    if groups and any(c for c in groups.values()) and not (len(groups) == 1 and "All" in groups):
        lines += ["", "| Group | " + " | ".join(STATES) + " |", "|---|" + "---|" * len(STATES)]
        for name, codes in sorted(groups.items()):
            counts = states.counts(codes)
            lines.append(f"| {name} | " + " | ".join(str(counts.get(s, 0)) for s in STATES) + " |")
    if held:
        lines += ["", f"On hold ({len(held)}):"]
        lines += [f"- {title_of(r)}{f' ({group_of(r)})' if group_of(r) != 'All' else ''}" for r in held[:20]]
    if recent_field:
        lines += ["", f"{recent_label(recent_hours)} ({len(recent)}):"]
        lines += [f"- {title_of(r)}: {text_of(value_of(r, recent_field))}" for r in recent[:20]]
    return "\n".join(lines).strip()


class FlowReport(FlowNode):
    """Records as an HTML dashboard in the project's outputs, plus a short markdown summary. Read-only."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.get_parameter_by_name(
            base.SESSION
        ).tooltip = "Optional: Flow Session's sg. The page then names the session's project. Report never calls Flow Production Tracking."
        self.add_parameter(
            ParameterString(
                name="title",
                default_value="Flow Production Tracking report",
                tooltip="The page's title.",
                allow_output=False,
            )
        )
        self.add_parameter(
            ParameterString(name="subtitle", default_value="", tooltip="One line under the title.", allow_output=False)
        )
        self.add_parameter(
            Parameter(
                name="entities",
                type="list",
                input_types=["list", "json", "any"],
                default_value=[],
                tooltip="The records to report on: Find's entities or matched output, or Create's entities.",
                allowed_modes={ParameterMode.INPUT},
            )
        )
        self.add_parameter(
            ParameterString(
                name="summary",
                default_value="",
                multiline=True,
                tooltip="Markdown shown at the top of the page, e.g. an agent's summary. Empty: no summary section.",
                allow_output=False,
            )
        )
        self.add_choice(
            "layout",
            LAYOUTS,
            "both",
            "table: one row per record. status by group: a stacked status bar per group. both: bars, then the table.",
        )
        self.add_choice(
            "group_by",
            ["", "entity", "entity.Shot.sg_sequence", "step", "sg_sequence", "task_assignees"],
            "",
            "The field that groups records for the status bars, e.g. entity.Shot.sg_sequence for Tasks by sequence. "
            "A dot path or a nested key; add ' as Label' to name it (entity.Shot.sg_sequence as Sequence). Empty: one "
            "bar for everything.",
            custom=True,
        )
        self.add_choice(
            "status_field",
            ["sg_status_list", ""],
            "sg_status_list",
            "The status field to colour and count by. Empty: no status columns or bars.",
            custom=True,
        )
        self.add_parameter(
            ParameterString(
                name="state_map",
                default_value=json.dumps(DEFAULT_STATE_MAP),
                multiline=True,
                tooltip="JSON mapping each status code to a state: done, active, review, waiting or hold. Codes it "
                "doesn't list count as waiting. Add your site's custom statuses here.",
                allow_output=False,
            )
        )
        self.add_parameter(
            Parameter(
                name="columns",
                type="list",
                input_types=["list", "str", "json", "any"],
                default_value=[],
                tooltip="Table columns as field codes, dot paths or nested keys (Version.code, Note_count). Add "
                "' as Label' to name one (Version.code as Latest version). Empty: the first fields of the records. "
                "The list fills in once records arrive.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={MultiOptions(choices=[""], placeholder="Select...", allow_user_created_options=True)},
            )
        )
        self.add_choice(
            "thumbnail_field",
            ["", "image", "Version.image"],
            "",
            "A field holding a thumbnail URL (image, or Version.image after a matched join). Each one is downloaded "
            "and embedded in the page, since Flow Production Tracking's URLs expire. Empty: no thumbnails.",
            custom=True,
        )
        self.add_parameter(
            ParameterBool(
                name="hold_list",
                default_value=True,
                tooltip="List the records whose status maps to hold.",
                allow_output=False,
            )
        )
        self.add_parameter(
            Parameter(
                name="related",
                type="list",
                input_types=["list", "json", "any"],
                default_value=[],
                tooltip="Records to join onto the rows, e.g. Versions from another Find. Each row gets the first one "
                "whose related_key points at it, readable as related.<field> in columns and thumbnail_field.",
                allowed_modes={ParameterMode.INPUT},
            )
        )
        self.add_choice(
            "related_key",
            ["", "sg_task", "entity"],
            "",
            "The field on the related records that points at a row: an entity (its id is compared) or a value "
            "compared with the row's id, else its name. E.g. sg_task to join Versions onto Tasks.",
            custom=True,
        )
        self.add_choice(
            "recent_field",
            ["", "updated_at", "created_at"],
            "",
            "A date field: records changed in the last recent_hours get a tile and a list. Empty: off.",
            custom=True,
        )
        self.add_parameter(
            ParameterInt(
                name="recent_hours",
                default_value=24,
                tooltip="How many hours count as recent.",
                allow_output=False,
            )
        )
        self.add_parameter(
            ParameterString(
                name="file_name",
                default_value="flow_report",
                tooltip="The page is written to reports/<file_name>.html in the project's outputs. Empty: no page, "
                "only the markdown and dashboard outputs.",
                allow_output=False,
            )
        )
        self.add_parameter(
            ParameterString(
                name="noun",
                default_value="",
                tooltip="What a row is, for the page and the status: shot, task, version. Empty: the records' type.",
                allow_output=False,
            )
        )
        self.add_parameter(
            Parameter(
                name="tiles",
                type="list",
                input_types=["list", "json", "str", "any"],
                default_value=[],
                tooltip="Your own tiles instead of the status counts: a list of {label, value} (optional state, note, "
                "delta {text, good}), e.g. from an Execute Python node.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
            )
        )
        self.add_output("html_file", "The page's path, in the project's outputs.", "str", hide_property=False)
        self.add_parameter(
            ParameterString(
                name="markdown",
                tooltip="A short text version: counts, groups, holds. Wire into DisplayTextAsMarkdown or an agent.",
                allow_input=False,
                allow_property=False,
                multiline=True,
                placeholder_text="the summary shows here after a run",
            )
        )
        self.add_output("dashboard", "The dashboard data the page was built from.", "json")
        self.finish_init()

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if not self._building and parameter.name == "entities" and isinstance(value, list):
            keys: list[str] = []
            for row in value[:20]:
                if isinstance(row, Mapping):
                    keys += [k for k in row if k not in keys and k not in ("type", "id")]
            if keys:
                self.set_choices("columns", keys, keep_current=False)

    def execute(self) -> tuple[str, str]:
        rows = self.get_parameter_value("entities") or []
        if isinstance(rows, str):
            rows = json.loads(rows) if rows.strip() else []
        if isinstance(rows, Mapping):
            rows = [rows]
        related = self.get_parameter_value("related") or []
        if isinstance(related, str):
            related = json.loads(related) if related.strip() else []
        columns = self.get_parameter_value("columns") or []
        if isinstance(columns, str):
            columns = [c.strip() for c in columns.split(",") if c.strip()]
        data, markdown = build(
            list(rows),
            title=str(self.get_parameter_value("title") or ""),
            subtitle=str(self.get_parameter_value("subtitle") or ""),
            summary=str(self.get_parameter_value("summary") or ""),
            layout=str(self.get_parameter_value("layout") or "both"),
            group_by=str(self.get_parameter_value("group_by") or "").strip(),
            status_field=str(self.get_parameter_value("status_field") or "").strip(),
            state_map=parse_state_map(self.get_parameter_value("state_map")),
            columns=[str(c) for c in columns if c],
            thumbnail_field=str(self.get_parameter_value("thumbnail_field") or "").strip(),
            hold_list=bool(self.get_parameter_value("hold_list")),
            recent_field=str(self.get_parameter_value("recent_field") or "").strip(),
            recent_hours=self.get_parameter_value("recent_hours") or 24,
            related=related if isinstance(related, list) else None,
            related_key=str(self.get_parameter_value("related_key") or "").strip(),
            noun=str(self.get_parameter_value("noun") or ""),
            given_tiles=self.get_parameter_value("tiles") or None,
        )
        handle = self.handle()
        if handle and handle.get("project") and not data.get("project"):
            data["project"] = str(handle["project"].get("name") or "")
        file_name = safe_file_name(str(self.get_parameter_value("file_name") or ""))
        path = ""
        if file_name:
            path = str(write_dashboard(data, base.OUTPUTS() / REPORTS / f"{file_name}.html"))
            markdown += f"\n\nReport: `{path}`"
        self.emit("html_file", path)
        self.emit("markdown", markdown)
        self.emit("dashboard", data)
        where = f" Wrote {path}." if path else " No page written (file_name is empty)."
        noun = str(self.get_parameter_value("noun") or "").strip() or next(
            (str(r["type"]) for r in rows if isinstance(r, Mapping) and r.get("type")), "record"
        )
        return "success", f"Report on {plural(len(rows), noun)}.{where}"
