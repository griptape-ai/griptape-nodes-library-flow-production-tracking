"""The change record and its node-key index.

Every NOW write leaves a trail in the project, written as it happens so it survives a node stopping partway:

    <outputs>/tracker_changes/<YYYY-MM-DD>-<run>.jsonl     one file per run, one JSON object per line
    <outputs>/tracker_changes/index.json                   node key -> that node's latest entries

A "planned" line goes in before each call, then "done" or "failed" after it. The line schema and the index format
are the dataclasses and writers below.

Where `<outputs>` comes from: `resolve_outputs_dir()` asks the engine to resolve the current project's `{outputs}`
directory macro (`GetPathForMacroRequest(ParsedMacro("{outputs}"))`, the same directory nodes save files to), and
falls back to `<engine config workspace_directory>/outputs`. Everything else takes the base directory as a
parameter, so tests pass `tmp_path`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

RECORD_DIR = "tracker_changes"
INDEX_FILE = "index.json"
RECORD_VERSION = 1
INDEX_VERSION = 1


class Status(StrEnum):
    PLANNED = "planned"
    DONE = "done"
    FAILED = "failed"


_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()
_next_seq: dict[Path, int] = {}


def _lock_for(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=_jsonable, ensure_ascii=False, sort_keys=False)


def safe_run_name(run: str) -> str:
    """Run tokens go into file names: keep letters, digits, dot, dash and underscore."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", run).strip("-.")
    return cleaned or "run"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---- the index ---------------------------------------------------------------------------------------------


class ChangeIndex:
    """`index.json`: for each node key, the run, record file, fingerprint and entries of its latest writes."""

    def __init__(self, base_dir: str | Path) -> None:
        self.dir = Path(base_dir) / RECORD_DIR
        self.path = self.dir / INDEX_FILE

    def read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": INDEX_VERSION, "nodes": {}}
        except json.JSONDecodeError:
            # A broken index must not stop writes; the run files still hold everything.
            return {"version": INDEX_VERSION, "nodes": {}}
        if not isinstance(data, dict) or not isinstance(data.get("nodes"), dict):
            return {"version": INDEX_VERSION, "nodes": {}}
        return data

    def get(self, node_key: str) -> dict[str, Any] | None:
        return self.read()["nodes"].get(node_key)

    def update(self, node_key: str, change: Callable[[dict[str, Any] | None], dict[str, Any] | None]) -> None:
        """Read, change one node's entry (None removes it), write back atomically."""
        with _lock_for(self.path):
            data = self.read()
            entry = change(data["nodes"].get(node_key))
            if entry is None:
                data["nodes"].pop(node_key, None)
            else:
                data["nodes"][node_key] = entry
            data["version"] = INDEX_VERSION
            _write_atomic(self.path, json.dumps(data, default=_jsonable, ensure_ascii=False, indent=1) + "\n")


# ---- the run file -------------------------------------------------------------------------------------------


class ChangeRecord:
    """Appends to one run's JSON Lines file. Several nodes in the same run can share the file."""

    def __init__(
        self,
        base_dir: str | Path,
        run: str,
        *,
        tracker: str = "",
        today: date | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.run = run
        self.tracker = tracker
        self._clock = clock or (lambda: datetime.now(UTC))
        day = (today or self._clock().date()).isoformat()
        self.path = self.base_dir / RECORD_DIR / f"{day}-{safe_run_name(run)}.jsonl"
        self.index = ChangeIndex(self.base_dir)
        self._planned: dict[int, dict[str, Any]] = {}

    # -- writing

    def _seq(self) -> int:
        if self.path not in _next_seq:
            last = 0
            for line in self.lines():
                last = max(last, int(line.get("seq") or 0))
            _next_seq[self.path] = last
        _next_seq[self.path] += 1
        return _next_seq[self.path]

    def _append(self, line: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(_dumps(line) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def begin(self, node_key: str, fingerprint: str | None = None) -> None:
        """A node is about to write: its index entry now points at this run and starts empty."""
        record_name = self.path.name

        def reset(_old: dict[str, Any] | None) -> dict[str, Any]:
            return {
                "run": self.run,
                "record": record_name,
                "fingerprint": fingerprint,
                "updated": self._clock().isoformat(),
                "entries": [],
            }

        self.index.update(node_key, reset)

    def planned(
        self,
        *,
        node: str,
        call: str,
        entity_type: str,
        ids: Iterable[Any] = (),
        old: Any = None,
        new: Any = None,
        node_key: str | None = None,
        fingerprint: str | None = None,
    ) -> int:
        """Write the "planned" line before a call. Returns its sequence number for `done` / `failed`."""
        with _lock_for(self.path):
            seq = self._seq()
            line = {
                "v": RECORD_VERSION,
                "ts": self._clock().isoformat(),
                "run": self.run,
                "seq": seq,
                "status": Status.PLANNED.value,
                "tracker": self.tracker,
                "node": node,
                "node_key": node_key,
                "call": call,
                "entity_type": entity_type,
                "ids": list(ids),
                "old": old,
                "new": new,
                "error": None,
                "fingerprint": fingerprint,
            }
            self._append(line)
        self._planned[seq] = line
        self._index_entry(line)
        return seq

    def done(self, seq: int, *, ids: Iterable[Any] | None = None, new: Any = None) -> None:
        """The call worked. `ids` are the records it made or changed; `new` what the tracker returned, if useful."""
        self._finish(seq, Status.DONE, ids=ids, new=new)

    def failed(self, seq: int, error: str | BaseException) -> None:
        self._finish(seq, Status.FAILED, error=str(error))

    def _finish(
        self,
        seq: int,
        status: Status,
        *,
        ids: Iterable[Any] | None = None,
        new: Any = None,
        error: str | None = None,
    ) -> None:
        planned = self._planned.get(seq)
        if planned is None:
            msg = f"No planned line {seq} in this change record. Call planned() before done() or failed()."
            raise KeyError(msg)
        line = {
            **planned,
            "ts": self._clock().isoformat(),
            "status": status.value,
            "ids": list(ids) if ids is not None else planned["ids"],
            "new": new if new is not None else planned["new"],
            "error": error,
        }
        with _lock_for(self.path):
            self._append(line)
        self._index_entry(line)

    def _index_entry(self, line: dict[str, Any]) -> None:
        node_key = line.get("node_key")
        if not node_key:
            return
        entry_line = {
            "seq": line["seq"],
            "status": line["status"],
            "call": line["call"],
            "entity_type": line["entity_type"],
            "ids": line["ids"],
        }

        def add(old: dict[str, Any] | None) -> dict[str, Any]:
            entry = old if old and old.get("run") == self.run else None
            if entry is None:
                entry = {
                    "run": self.run,
                    "record": self.path.name,
                    "fingerprint": line.get("fingerprint"),
                    "entries": [],
                }
            entries = [e for e in entry.get("entries", []) if e.get("seq") != line["seq"]]
            entries.append(entry_line)
            entries.sort(key=lambda e: e["seq"])
            return {**entry, "updated": line["ts"], "entries": entries}

        self.index.update(node_key, add)

    # -- reading

    def lines(self) -> list[dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        out = []
        for raw in text.splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                out.append(json.loads(raw))
            except json.JSONDecodeError:
                continue  # a line cut short by a crash; the lines around it still count
        return out


def node_key(workflow: str, node_name: str) -> str:
    """The suggested node key: stable while the workflow and node keep their names."""
    return f"{workflow or '(unsaved)'}/{node_name}"


# ---- where the project keeps outputs ------------------------------------------------------------------------------


def resolve_outputs_dir() -> Path:
    """The current project's outputs directory, from the running engine. Needs griptape_nodes."""
    from griptape_nodes.common.macro_parser.core import ParsedMacro
    from griptape_nodes.retained_mode.events.project_events import (
        GetPathForMacroRequest,
        GetPathForMacroResultSuccess,
    )
    from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

    result = GriptapeNodes.handle_request(GetPathForMacroRequest(parsed_macro=ParsedMacro("{outputs}"), variables={}))
    if isinstance(result, GetPathForMacroResultSuccess):
        return Path(result.absolute_path)
    return Path(GriptapeNodes.ConfigManager().workspace_path) / "outputs"
