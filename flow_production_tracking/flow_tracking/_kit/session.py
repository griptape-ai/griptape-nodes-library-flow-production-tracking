"""The per-run registry, keyed by the session handle.

A run context holds what lives for one run of a workflow and must not be saved in it: the run token, the run's
write total, a live tracker session object (ftrack keeps one `ftrack_api.Session` per run) and end-of-run hooks
(ftrack rolls back what was staged and never committed).

How a run starts and ends
-------------------------
The engine has no "workflow run started" hook a library can rely on for every way a node runs (whole flow, from
a node, a single node). So:

- **Start:** the Session node calls `REGISTRY.start_run(key)` every time it processes. It is upstream of every
  tracker node, so it processes first in a run. Its handle carries the new token. Starting a run ends the
  previous run under the same key: its hooks are called, so leftovers (an uncommitted ftrack session) are cleaned
  up at the latest when the next run starts.
- **End, when the engine says so:** a library can also end runs as soon as a flow finishes by returning
  `run_end_listeners()` from its `AdvancedNodeLibrary.get_execution_event_listeners()`. They listen for
  `ControlFlowResolvedEvent` and `ControlFlowCancelledEvent` and call `REGISTRY.end_all()`. Those events carry no
  run id, so they end every open run in the process; that's fine because only one flow runs at a time today.

Downstream nodes look their context up with `REGISTRY.for_handle(handle)`. A handle whose token isn't the
current one for its key raises `StaleRunError` telling the user to run the Session node again.
"""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .errors import StaleRunError
from .run import DEFAULT_RUN_TOTAL, RunBudget

#: Keys the kit adds to a Session node's handle. The library adds its own (site, project, schema key).
HANDLE_KEY = "session_key"
HANDLE_RUN = "run"

EndHook = Callable[["RunContext", str], None]


def new_token(now: datetime | None = None) -> str:
    """Sortable and file-name safe: "20261204T124501-3fa9c1"."""
    now = now or datetime.now(UTC)
    return f"{now:%Y%m%dT%H%M%S}-{secrets.token_hex(3)}"


@dataclass
class RunContext:
    key: str
    token: str
    started: datetime
    budget: RunBudget
    live: Any = None  # the tracker's live session object, if the library keeps one per run
    data: dict[str, Any] = field(default_factory=dict)  # anything else the library keeps for the run
    hooks: list[EndHook] = field(default_factory=list)
    ended: bool = False

    def on_end(self, hook: EndHook) -> None:
        """Call `hook(context, reason)` when the run ends. Reasons: "new run", "flow finished", "cancelled"..."""
        self.hooks.append(hook)


class RunRegistry:
    def __init__(self) -> None:
        self._runs: dict[str, RunContext] = {}
        self._lock = threading.RLock()
        #: Errors raised by end hooks, newest last, so a node can report them. Hooks never stop a run starting.
        self.hook_errors: list[tuple[str, str, BaseException]] = []

    def start_run(
        self,
        key: str,
        *,
        total: int = DEFAULT_RUN_TOTAL,
        session_label: str = "the Session node",
        token: str | None = None,
    ) -> RunContext:
        """Begin a new run for `key`, ending the previous one first (its hooks run with reason "new run")."""
        with self._lock:
            self._end(key, "new run")
            context = RunContext(
                key=key,
                token=token or new_token(),
                started=datetime.now(UTC),
                budget=RunBudget(total=total, session_label=session_label),
            )
            self._runs[key] = context
            return context

    def get(self, key: str, token: str | None = None) -> RunContext:
        with self._lock:
            context = self._runs.get(key)
        if context is None or context.ended:
            msg = "This session's run has ended or the engine restarted. Run the Session node again."
            raise StaleRunError(msg)
        if token is not None and token != context.token:
            msg = (
                "The session handle is from an earlier run. Run the Session node again so every node gets the new one."
            )
            raise StaleRunError(msg)
        return context

    def for_handle(self, handle: Mapping[str, Any] | None) -> RunContext:
        if not isinstance(handle, Mapping) or HANDLE_KEY not in handle:
            msg = "No session handle. Wire the Session node's handle into session."
            raise StaleRunError(msg)
        return self.get(str(handle[HANDLE_KEY]), handle.get(HANDLE_RUN))

    def end_run(self, key: str, reason: str = "ended", token: str | None = None) -> bool:
        """End `key`'s run (only if it is still `token`, when given). True if a run was ended."""
        with self._lock:
            context = self._runs.get(key)
            if context is None or (token is not None and context.token != token):
                return False
            return self._end(key, reason)

    def end_all(self, reason: str = "ended") -> int:
        with self._lock:
            return sum(self._end(key, reason) for key in list(self._runs))

    def active(self) -> list[RunContext]:
        with self._lock:
            return [c for c in self._runs.values() if not c.ended]

    def _end(self, key: str, reason: str) -> bool:
        context = self._runs.pop(key, None)
        if context is None or context.ended:
            return False
        context.ended = True
        for hook in context.hooks:
            try:
                hook(context, reason)
            except Exception as exc:  # noqa: BLE001 - one broken hook must not block the others or the next run
                self.hook_errors.append((key, reason, exc))
        context.live = None
        return True


REGISTRY = RunRegistry()


def handle_fields(context: RunContext) -> dict[str, str]:
    """The kit's part of a Session node's handle: merge it into the library's {site, project, schema key}."""
    return {HANDLE_KEY: context.key, HANDLE_RUN: context.token}


def run_end_listeners(registry: RunRegistry | None = None) -> list[tuple[type, Callable[[Any], None]]]:
    """For `AdvancedNodeLibrary.get_execution_event_listeners()`: end open runs when a flow finishes or is cancelled."""
    from griptape_nodes.retained_mode.events.execution_events import (
        ControlFlowCancelledEvent,
        ControlFlowResolvedEvent,
    )

    reg = registry or REGISTRY

    def finished(_event: Any) -> None:
        reg.end_all("flow finished")

    def cancelled(_event: Any) -> None:
        reg.end_all("cancelled")

    return [(ControlFlowResolvedEvent, finished), (ControlFlowCancelledEvent, cancelled)]
