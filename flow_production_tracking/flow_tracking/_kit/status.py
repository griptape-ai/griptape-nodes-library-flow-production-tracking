"""The status text every tracker node shows: one outcome line, then the exact API calls it made or would make.

Both libraries put this in the node's status panel (no separate "calls" output), so a TD reads what happened and
the call that did it in one place, the same way on ShotGrid and ftrack.
"""

from __future__ import annotations

from collections.abc import Iterable

MAX_CALLS = 6


def status_text(outcome: str, calls: Iterable[str] = (), *, limit: int = MAX_CALLS) -> str:
    """`outcome`, a blank line, then up to `limit` calls (one per line) and "+N more" for the rest.

    >>> status_text("Dry run: 2 creates on Shot.", ['sg.create("Shot", {...})', 'sg.create("Shot", {...})'])
    'Dry run: 2 creates on Shot.\\n\\nsg.create("Shot", {...})\\nsg.create("Shot", {...})'
    """
    lines = [str(c).strip() for c in calls if str(c).strip()]
    if not lines:
        return outcome
    shown = lines[:limit]
    if len(lines) > limit:
        shown.append(f"+{len(lines) - limit} more")
    return f"{outcome}\n\n" + "\n".join(shown)
