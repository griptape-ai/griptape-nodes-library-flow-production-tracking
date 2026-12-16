"""Errors the kit raises. Every message says what to change, so a node can show it as its status as is."""

from __future__ import annotations


class KitError(Exception):
    """Base class for everything the kit raises."""


class RunModeError(KitError, ValueError):
    """A `run` value that isn't one of the node's run settings."""


class WriteRefused(KitError):
    """A write that the write guard stopped before anything was sent."""


class FanOutError(WriteRefused):
    """A list wired into a single-value input without "one per item"."""


class WriteLimitError(WriteRefused):
    """More calls than the node's `max_writes`."""


class RunLimitError(WriteRefused):
    """More calls than are left in the run's write total (held by the Session)."""


class ProjectScopeError(WriteRefused):
    """A write outside the session's project or the site's allow-list."""


class PendingEntityError(KitError):
    """A node that writes now got an entity that only exists once an upstream node runs."""


class FilterError(KitError, ValueError):
    """A filter list or where clause that can't be sent. `problems` lists each one."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


class StaleRunError(KitError):
    """A session handle from a run the registry no longer holds."""


class RerunError(KitError):
    """The last run with the same inputs stopped partway, so a re-run would duplicate what it made."""
