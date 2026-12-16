"""Re-run memory: a write node on NOW remembers what it made.

Running the workflow again with the same inputs must not make the same records twice. The node fingerprints its
normalised inputs; when the index (record.py) says its latest NOW writes had that fingerprint and all
finished, the node reuses those ids and reports "already made ...". Turning on "write again" forces new writes.

If the latest writes with the same fingerprint stopped partway, a re-run would duplicate the ones that worked, so
the node refuses until someone checks the record and turns on "write again".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .errors import RerunError
from .record import ChangeIndex, Status


def normalise(value: Any) -> Any:
    """A canonical, JSON-safe form: sorted dict keys, lists for tuples and sets, entities as {type, id}."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, Mapping):
        if "type" in value and "id" in value:
            entity = {"type": normalise(value["type"]), "id": normalise(value["id"])}
            if value.get("pending"):
                entity["pending"] = str(value["pending"])
            return entity
        return {str(k): normalise(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, set | frozenset):
        return sorted((normalise(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, list | tuple):
        return [normalise(v) for v in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def fingerprint(call: str, inputs: Mapping[str, Any], *, scope: Mapping[str, Any] | None = None) -> str:
    """A stable hash of the call and its normalised inputs. Leave out run settings (run, max writes, write again).

    `scope` is where the writes land (site, Session project): the same inputs on another site or project are new
    writes, not a re-run.
    """
    body: dict[str, Any] = {"call": call, "inputs": normalise(dict(inputs))}
    if scope is not None:
        body["scope"] = normalise(dict(scope))
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Reuse:
    """What the node made last time with the same inputs."""

    run: str
    record: str
    entities: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ids(self) -> list[Any]:
        return [e["id"] for e in self.entities]

    def message(self, write_again_label: str = "write again") -> str:
        by_type: dict[str, list[str]] = {}
        for entity in self.entities:
            by_type.setdefault(str(entity["type"]), []).append(str(entity["id"]))
        made = "; ".join(f"{t} {', '.join(ids)}" for t, ids in by_type.items()) or "nothing"
        return (
            f"Already made {made} with these inputs (run {self.run}). Reusing them; turn on {write_again_label} "
            f"to make new ones."
        )


def _entities_from(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for entry in entries:
        for entity_id in entry.get("ids") or []:
            if isinstance(entity_id, Mapping):
                out.append({"type": entity_id.get("type", entry.get("entity_type")), "id": entity_id.get("id")})
            else:
                out.append({"type": entry.get("entity_type"), "id": entity_id})
    return out


def check_rerun(index: ChangeIndex, node_key: str, fp: str, *, write_again: bool = False) -> Reuse | None:
    """None: write. A `Reuse`: skip the writes and output its entities. Raises `RerunError` after a partial run."""
    if write_again:
        return None
    entry = index.get(node_key)
    if not entry or entry.get("fingerprint") != fp:
        return None
    entries = entry.get("entries") or []
    if not entries:
        return None
    statuses = {e.get("status") for e in entries}
    if statuses == {Status.DONE.value}:
        return Reuse(run=str(entry.get("run")), record=str(entry.get("record")), entities=_entities_from(entries))
    done = [e for e in entries if e.get("status") == Status.DONE.value]
    msg = (
        f"The last run with these inputs (run {entry.get('run')}) stopped partway: {len(done)} of {len(entries)} "
        f"writes finished. Check {entry.get('record')} in the project's tracker_changes folder, then turn on "
        f"write again to write them all again, or change the inputs."
    )
    raise RerunError(msg)
