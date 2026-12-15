"""Pending entities: "the record this node will make", so a chain can dry-run before anything exists.

ShotGrid (dry run, batch): `{"type": "Note", "id": None, "pending": "ShotGrid Create:1"}`. The `pending` value is
the name of the node that will make it and the item's number in that node's writes (1-based).

ftrack (stage): `{"type": "Shot", "id": "<uuid>", "pending": "staged"}`. `session.create` gives a real id before
commit, so staged writes can refer to each other, but the record is not on the server until a commit.

A node that writes now refuses a pending entity (`require_real`) and names the node to run first.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .errors import PendingEntityError
from .run import RunLabels

PENDING_KEY = "pending"
STAGED = "staged"


def make_pending(entity_type: str, node: str, n: int = 1, **extra: Any) -> dict[str, Any]:
    """The entity `node` will make as its `n`th write. Extra keys (e.g. a name for the preview) are kept."""
    return {"type": entity_type, "id": None, PENDING_KEY: f"{node}:{n}", **extra}


def make_staged(entity_type: str, entity_id: str | int, **extra: Any) -> dict[str, Any]:
    """ftrack: a created-but-uncommitted entity. It has its real id."""
    return {"type": entity_type, "id": entity_id, PENDING_KEY: STAGED, **extra}


def is_pending(value: Any) -> bool:
    """True for both shapes: not-yet-made (id None) and staged (real id, not committed)."""
    return isinstance(value, dict) and bool(value.get(PENDING_KEY))


def is_staged(value: Any) -> bool:
    return isinstance(value, dict) and value.get(PENDING_KEY) == STAGED


def pending_node(value: Any) -> str | None:
    """The node that will make a pending entity, or None (not pending, or staged)."""
    if not is_pending(value) or is_staged(value):
        return None
    node, sep, _n = str(value[PENDING_KEY]).rpartition(":")
    return node if sep else str(value[PENDING_KEY])


def find_pending(value: Any) -> Iterator[dict[str, Any]]:
    """Every pending entity inside `value`: a list, a data dict, a filter list or a batch request."""
    if is_pending(value):
        yield value
        return
    if isinstance(value, dict):
        for item in value.values():
            yield from find_pending(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from find_pending(item)


def require_real(
    value: Any,
    *,
    input_name: str,
    labels: RunLabels,
    allow_staged: bool = False,
) -> None:
    """Raise if `value` holds a pending entity a NOW write can't use.

    `allow_staged`: ftrack nodes that commit the same session (Commit, an upload that commits first) may take
    staged entities.
    """
    for entity in find_pending(value):
        if is_staged(entity):
            if allow_staged:
                continue
            msg = (
                f"Not {labels.now_past}: {input_name} is a staged {entity.get('type', 'entity')} that isn't "
                f"committed yet. {labels.now.capitalize()} it first, or wire it into a node that commits it."
            )
            raise PendingEntityError(msg)
        node = pending_node(entity) or "the node that makes it"
        msg = (
            f"Not {labels.now_past}: {input_name} is still a pending {entity.get('type', 'entity')} from {node}. "
            f"Set {node} to {labels.now} and run it first."
        )
        raise PendingEntityError(msg)
