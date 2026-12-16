"""The run setting and the write guard.

`RunMode` is the kit's word: DRY (preview, write nothing), NOW (write now, one call at a time) and DEFER (hand the
calls to a later node: ShotGrid Batch, or ftrack's session to commit). Each library shows its own labels.

The guard checks, in this order, before a node sends anything:

1. fan-out: a list wired into a single-value input is an error unless "one per item" is on (`expand`);
2. project scope: the session's project, narrowed by an optional allow-list secret (`check_project`); records with
   no project (people, groups, steps...) are site-wide and refused, except the session's own project record
   (`check_record`);
3. the node's `max_writes` (default 10) and then the run's total (default 50, held by the Session), NOW only
   (`check_count`).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .errors import (
    FanOutError,
    ProjectScopeError,
    RunLimitError,
    RunModeError,
    WriteLimitError,
)
from .models import Ref

DEFAULT_MAX_WRITES = 10
DEFAULT_RUN_TOTAL = 50


class RunMode(StrEnum):
    DRY = "dry"
    NOW = "now"
    DEFER = "defer"


@dataclass(frozen=True)
class RunLabels:
    """A library's words for the three run values, and the secret that narrows its writable projects."""

    tracker: str
    dry: str
    now: str
    defer: str
    now_past: str  # "executed", "committed": for "Not executed: ..."
    write_projects_secret: str

    def label(self, mode: RunMode) -> str:
        return {RunMode.DRY: self.dry, RunMode.NOW: self.now, RunMode.DEFER: self.defer}[mode]

    def choices(self, offered: Sequence[RunMode] = (RunMode.DRY, RunMode.NOW, RunMode.DEFER)) -> list[str]:
        """Dropdown choices, dry run first (new write nodes start on dry run)."""
        return [self.label(m) for m in RunMode if m in offered]

    @property
    def default(self) -> str:
        return self.dry

    def parse(
        self,
        value: Any,
        offered: Sequence[RunMode] = (RunMode.DRY, RunMode.NOW, RunMode.DEFER),
        node: str = "this node",
    ) -> RunMode:
        """A label, a RunMode or its value ("now"), as set by hand or wired in by automation."""
        if isinstance(value, RunMode):
            mode = value
        else:
            text = str(value or "").strip().casefold()
            by_text = {self.label(m).casefold(): m for m in RunMode}
            by_text.update({m.value: m for m in RunMode})
            by_text.update({m.name.casefold(): m for m in RunMode})
            if text not in by_text:
                msg = f"run is {value!r}. Use one of: {', '.join(self.choices(offered))}."
                raise RunModeError(msg)
            mode = by_text[text]
        if mode not in offered:
            msg = f"run is {self.label(mode)}, but {node} doesn't offer it. Use one of: {', '.join(self.choices(offered))}."
            raise RunModeError(msg)
        return mode


SHOTGRID_LABELS = RunLabels(
    tracker="ShotGrid",
    dry="dry run",
    now="execute",
    defer="batch",
    now_past="executed",
    write_projects_secret="SHOTGRID_WRITE_PROJECTS",
)
FTRACK_LABELS = RunLabels(
    tracker="ftrack",
    dry="dry run",
    now="commit",
    defer="stage",
    now_past="committed",
    write_projects_secret="FTRACK_WRITE_PROJECTS",
)


# ---- the run's write total -------------------------------------------------------------------------------


@dataclass
class RunBudget:
    """Writes left in one run. The Session's run context holds one; every NOW node reserves from it."""

    total: int = DEFAULT_RUN_TOTAL
    used: int = 0
    session_label: str = "the Session node"
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def remaining(self) -> int:
        return max(self.total - self.used, 0)

    def reserve(self, count: int, node: str) -> None:
        with self._lock:
            if self.used + count > self.total:
                msg = (
                    f"Stopped before writing: {node} would make {count} more writes, and this run has "
                    f"{self.remaining} of its {self.total} left. Raise the run limit on {self.session_label}, "
                    f"or split the work across runs."
                )
                raise RunLimitError(msg)
            self.used += count

    def release(self, count: int) -> None:
        """Give back writes reserved but not made (a node that stopped partway)."""
        with self._lock:
            self.used = max(self.used - max(count, 0), 0)


# ---- project scope ------------------------------------------------------------------------------------------------


ProjectLike = Ref | Mapping[str, Any] | str | int


def parse_write_projects(secret: str | None) -> list[str]:
    """`SHOTGRID_WRITE_PROJECTS=Demo, 101` -> ["Demo", "101"]. Empty or unset: no extra limit."""
    return [part.strip() for part in (secret or "").split(",") if part.strip()]


def _project_keys(project: ProjectLike) -> tuple[str | None, str | None]:
    """(id, name) as strings, either None when unknown."""
    if isinstance(project, Ref):
        return str(project.id), project.name or None
    if isinstance(project, Mapping):
        pid = project.get("id")
        name = project.get("name") or project.get("code")
        return (None if pid is None else str(pid)), (str(name) if name else None)
    if isinstance(project, int):
        return str(project), None
    text = str(project).strip()
    return (text if text.isdigit() else None), (None if text.isdigit() else text)


def project_name(project: ProjectLike) -> str:
    pid, name = _project_keys(project)
    return name or (f"project {pid}" if pid else "an unnamed project")


def same_project(a: ProjectLike, b: ProjectLike) -> bool:
    a_id, a_name = _project_keys(a)
    b_id, b_name = _project_keys(b)
    if a_id is not None and b_id is not None:
        return a_id == b_id
    if a_name is not None and b_name is not None:
        return a_name.casefold() == b_name.casefold()
    return False


def in_allow_list(project: ProjectLike, allowed: Sequence[str]) -> bool:
    pid, name = _project_keys(project)
    wanted = {a.casefold() for a in allowed}
    return (pid is not None and pid.casefold() in wanted) or (name is not None and name.casefold() in wanted)


def check_project_scope(
    target: ProjectLike | None,
    session_project: ProjectLike | None,
    allowed: Sequence[str] = (),
    *,
    secret_name: str = "the write-projects secret",
) -> None:
    """Refuse writes outside the session's project, and when the session's project isn't on the allow-list.

    `target` is the project the write lands in (None: the node writes into the session's project).
    """
    if session_project is None:
        msg = "Refused: the session has no project. Pick a project on the Session node before writing."
        raise ProjectScopeError(msg)
    if allowed and not in_allow_list(session_project, allowed):
        msg = (
            f"Refused: {secret_name} only allows writes to {', '.join(allowed)}, and this session's project is "
            f"{project_name(session_project)}. Pick one of those projects on the Session node, or change "
            f"{secret_name} in Settings > API Keys & Secrets."
        )
        raise ProjectScopeError(msg)
    if target is not None and not same_project(target, session_project):
        msg = (
            f"Refused: {project_name(target)} isn't one of this session's writable projects "
            f"({project_name(session_project)})."
        )
        raise ProjectScopeError(msg)


def check_site_wide(
    entity_type: str,
    entity_id: Any,
    session_project: ProjectLike | None,
    *,
    project_type: str = "Project",
) -> None:
    """Refuse a write to a record with no project field: it's site-wide, outside any session's project.

    The one exception is the session's own project record (`project_type` with the session project's id). A new
    project record (`entity_id` None) is refused too.
    """
    session = project_name(session_project) if session_project is not None else "none"
    if entity_type == project_type:
        if entity_id is not None and session_project is not None and same_project(entity_id, session_project):
            return
        which = f"{project_type} {entity_id}" if entity_id is not None else f"a new {project_type}"
        msg = (
            f"Refused: {which} isn't this session's project ({session}). {project_type} records are site-wide, "
            f"outside the session's project; write nodes only change the session's own {project_type} record."
        )
        raise ProjectScopeError(msg)
    msg = (
        f"Refused: {entity_type} records are site-wide, outside the session's project ({session}), so write nodes "
        f"don't change them. Make this change on the site itself."
    )
    raise ProjectScopeError(msg)


# ---- the guard ---------------------------------------------------------------------------------------------------


def _is_list(value: Any) -> bool:
    return isinstance(value, list | tuple)


@dataclass
class WriteGuard:
    """The checks one write node runs before sending anything. Build one per run of the node."""

    node: str  # the node's name, for messages: "ShotGrid Create"
    mode: RunMode
    labels: RunLabels
    max_writes: int = DEFAULT_MAX_WRITES
    session_project: ProjectLike | None = None
    allowed_projects: Sequence[str] = ()

    # -- fan-out (rule 4)

    def expand(
        self,
        inputs: Mapping[str, Any],
        single: Iterable[str],
        *,
        one_per_item: bool,
        noun: str = "records",
    ) -> list[dict[str, Any]]:
        """Turn the node's inputs into one dict per write.

        `single` names the inputs that take one value. A list of one is that value. Without "one per item", a
        longer list into one of them is an error. With it, each list gives one write per item; several lists must
        have the same length, and single values are repeated for every item.
        """
        single = list(single)
        values = dict(inputs)
        lists = {name: list(values[name]) for name in single if name in values and _is_list(values[name])}
        for name, items in lists.items():
            if len(items) == 1:
                values[name] = items[0]
            elif not items and not one_per_item:
                values[name] = None
        many = {name: items for name, items in lists.items() if len(items) != 1 and (one_per_item or items)}
        if not one_per_item:
            for name, items in many.items():
                msg = (
                    f'{name} takes one value but got a list of {len(items)}. Turn on "one per item" to make '
                    f"{len(items)} {noun}, or wire a single value."
                )
                raise FanOutError(msg)
            return [values]
        if not many:
            return [values]
        lengths = {name: len(items) for name, items in many.items()}
        if len(set(lengths.values())) > 1:
            parts = ", ".join(f"{name} has {n}" for name, n in lengths.items())
            msg = (
                f'"one per item" needs lists of the same length, but {parts}. Wire lists that line up, or a '
                f"single value into all but one of them."
            )
            raise FanOutError(msg)
        count = next(iter(lengths.values()))
        return [{**values, **{name: items[i] for name, items in many.items()}} for i in range(count)]

    # -- project scope (rule 3)

    def check_project(self, target: ProjectLike | None = None) -> None:
        check_project_scope(
            target,
            self.session_project,
            self.allowed_projects,
            secret_name=self.labels.write_projects_secret,
        )

    def check_record(
        self, entity_type: str, entity_id: Any = None, project: ProjectLike | None = None, *, has_project: bool
    ) -> None:
        """One record a write lands on: its project when the type has one, else the site-wide refusal."""
        if has_project:
            self.check_project(project or None)
        else:
            self.check_project()
            check_site_wide(entity_type, entity_id, self.session_project)

    # -- write limits (rule 2)

    def over_limit(self, count: int) -> bool:
        return count > self.max_writes

    def limit_note(self, count: int, call: str = "writes") -> str:
        """For a dry run's status: empty, or what NOW would do with this many calls."""
        if not self.over_limit(count):
            return ""
        return f"{self.labels.now} would stop: {count} {call} is over max writes ({self.max_writes})."

    def check_count(
        self,
        count: int,
        *,
        call: str = "writes",
        budget: RunBudget | None = None,
        narrow: str = "narrow the inputs",
    ) -> None:
        """NOW only: refuse more calls than `max_writes`, then reserve them from the run's total."""
        if self.mode is not RunMode.NOW:
            return
        if self.max_writes < 0:
            msg = f"max writes is {self.max_writes}. Set it to 0 or more."
            raise WriteLimitError(msg)
        if self.over_limit(count):
            msg = (
                f"Stopped before writing: {count} {call} is over max writes ({self.max_writes}). "
                f"Raise max writes to {self.labels.now} them, or {narrow}."
            )
            raise WriteLimitError(msg)
        if budget is not None:
            budget.reserve(count, self.node)
