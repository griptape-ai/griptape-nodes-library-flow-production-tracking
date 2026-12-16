"""HTML dashboards for tracker workflows.

A workflow collects data (entities from a find, an agent's summary), shapes it into a `Dashboard`, and calls
`write(dashboard, path)`. The result is one self-contained HTML page: no network, works from disk or as an attachment.

The page's data contract is the `Dashboard` model below. Production
statuses differ per tracker and per studio, so a workflow maps each status onto one of five states with
`StateMap`: done, active, review, waiting, hold. The page colours and orders by state and always shows the
tracker's own status label beside it.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

STATES = ("done", "active", "review", "waiting", "hold")
State = Literal["done", "active", "review", "waiting", "hold"]
PLACEHOLDER = "/*__DASHBOARD_DATA__*/null"


class Status(BaseModel):
    """A tracker status as shown on the page: the tracker's own label, and the state it maps to."""

    label: str
    state: State | None = None


class Delta(BaseModel):
    text: str  # "+3 since yesterday"
    good: bool | None = None  # True = shown as good, False = bad, None = neutral


class Tile(BaseModel):
    label: str
    value: int | float | str
    delta: Delta | None = None
    note: str = ""
    state: State | None = None  # adds the state's colour swatch beside the label


class Column(BaseModel):
    key: str
    label: str = ""
    kind: Literal["text", "number", "date", "status", "thumbnail", "link", "entity"] = "text"


class MarkdownSection(BaseModel):
    type: Literal["markdown"] = "markdown"
    title: str = ""
    note: str = ""
    text: str


class BarRow(BaseModel):
    label: str
    counts: dict[State, int] = Field(default_factory=dict)


class StatusBarsSection(BaseModel):
    type: Literal["status_bars"] = "status_bars"
    title: str = ""
    note: str = ""
    group_label: str = "Group"
    rows: list[BarRow] = Field(default_factory=list)


class TableSection(BaseModel):
    type: Literal["table"] = "table"
    title: str = ""
    note: str = ""
    columns: list[Column]
    rows: list[dict[str, Any]] = Field(default_factory=list)
    empty: str = "No rows."


class ListItem(BaseModel):
    title: str
    detail: str = ""
    meta: str = ""
    status: Status | None = None
    thumbnail: str | None = None


class ListSection(BaseModel):
    type: Literal["list"] = "list"
    title: str = ""
    note: str = ""
    items: list[ListItem] = Field(default_factory=list)
    empty: str = "Nothing here."


Section = MarkdownSection | StatusBarsSection | TableSection | ListSection


class Dashboard(BaseModel):
    title: str
    subtitle: str = ""
    tracker: str = ""  # "ShotGrid", "ftrack"
    project: str = ""
    generated_at: str = Field(default_factory=lambda: datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"))
    state_labels: dict[State, str] = Field(default_factory=dict)  # rename a state for this report
    tiles: list[Tile] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    footer: str = ""


class StateMap:
    """Map a tracker's status codes or names onto the five states.

    Studios name statuses differently, so workflows take the mapping as a setting. `default` is used for any status
    the mapping doesn't list.
    """

    def __init__(self, mapping: Mapping[str, str], default: str = "waiting") -> None:
        bad = {v for v in (*mapping.values(), default) if v not in STATES}
        if bad:
            msg = f"Unknown dashboard state(s) {sorted(bad)}: use {', '.join(STATES)}"
            raise ValueError(msg)
        self.mapping = {str(k).lower(): v for k, v in mapping.items()}
        self.default = default

    def state(self, status: Any) -> str:
        return self.mapping.get(str(status or "").lower(), self.default)

    def status(self, status: Any, label: str | None = None) -> Status:
        return Status(label=label or str(status or "—"), state=self.state(status))  # type: ignore[arg-type]

    def counts(self, statuses: Iterable[Any]) -> dict[str, int]:
        return dict(Counter(self.state(s) for s in statuses))


def render(dashboard: Dashboard | Mapping[str, Any]) -> str:
    """The complete HTML page for `dashboard` (a Dashboard, or a dict validated as one)."""
    model = dashboard if isinstance(dashboard, Dashboard) else Dashboard.model_validate(dict(dashboard))
    payload = json.dumps(model.model_dump(mode="json", exclude_none=True), ensure_ascii=False)
    # The JSON sits inside <script type="application/json">: "</script>" or "<!--" in a value would end or break it.
    # "<" only occurs inside JSON strings, so writing every one as the JSON escape \u003c is safe and stays valid JSON.
    payload = payload.replace("<", "\\u003c")
    template = resources.files(__package__).joinpath("template.html").read_text(encoding="utf-8")
    if PLACEHOLDER not in template:
        msg = "dashboard template is missing its data placeholder"
        raise RuntimeError(msg)
    return template.replace(PLACEHOLDER, payload, 1)


def write(dashboard: Dashboard | Mapping[str, Any], path: str | Path) -> Path:
    """Render `dashboard` and write it to `path` (folders are created). Returns the path."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(dashboard), encoding="utf-8")
    return out


__all__ = [
    "STATES",
    "BarRow",
    "Column",
    "Dashboard",
    "Delta",
    "ListItem",
    "ListSection",
    "MarkdownSection",
    "StateMap",
    "Status",
    "StatusBarsSection",
    "TableSection",
    "Tile",
    "render",
    "write",
]
