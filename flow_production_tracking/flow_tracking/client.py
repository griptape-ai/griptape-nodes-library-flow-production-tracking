"""Connecting to Flow Production Tracking: secrets, one `Shotgun` per site and script, and the session handle.

Credentials come from Settings > API Keys & Secrets (SHOTGRID_URL, SHOTGRID_SCRIPT_NAME, SHOTGRID_API_KEY). The
Session node outputs a handle, never a secret or the schema:

    {"site": "studio.shotgrid.autodesk.com", "project": {"type": "Project", "id": 101, "name": "Demo"},
     "schema_key": "studio.shotgrid.autodesk.com/101", "session_key": "...", "run": "<token>"}

Downstream nodes build their own `Shotgun` from the same secrets (`connect()` keeps one per site and script in this
process); the handle tells them which site and project, and the run registry gives writes their run budget.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import Any

URL = "SHOTGRID_URL"
SCRIPT = "SHOTGRID_SCRIPT_NAME"
KEY = "SHOTGRID_API_KEY"
WRITE_PROJECTS = "SHOTGRID_WRITE_PROJECTS"
REQUIRED_SECRETS = (URL, SCRIPT, KEY)

SecretGetter = Callable[[str], str]


def _make_shotgun(url: str, script_name: str, api_key: str) -> Any:
    from shotgun_api3.shotgun import Shotgun

    return Shotgun(url, script_name=script_name, api_key=api_key)


#: Builds a Shotgun. Tests replace it with a fake.
FACTORY: Callable[[str, str, str], Any] = _make_shotgun

_connections: dict[tuple[str, str], Any] = {}
_lock = threading.Lock()


def engine_secret(key: str) -> str:
    """A secret's value from the engine (works in-process and in library workers); "" when unset or no engine."""
    try:
        from griptape_nodes.retained_mode.events.secrets_events import (
            GetSecretValueRequest,
            GetSecretValueResultSuccess,
        )
        from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

        result = GriptapeNodes.handle_request(GetSecretValueRequest(key=key, should_error_on_not_found=False))
    except Exception:  # noqa: BLE001 - no engine running
        return ""
    return str(result.value or "") if isinstance(result, GetSecretValueResultSuccess) else ""


def missing_secrets(secret: SecretGetter) -> list[str]:
    return [name for name in REQUIRED_SECRETS if not (secret(name) or "").strip()]


def missing_message(missing: list[str]) -> str:
    return f"Missing {', '.join(missing)}. Add them in Settings > API Keys & Secrets."


def site_of(url: str) -> str:
    return url.strip().rstrip("/").split("://", 1)[-1]


def connect(secret: SecretGetter) -> Any:
    """The process's `Shotgun` for these secrets, made on first use."""
    missing = missing_secrets(secret)
    if missing:
        raise RuntimeError(missing_message(missing))
    url, script = secret(URL).strip().rstrip("/"), secret(SCRIPT).strip()
    with _lock:
        sg = _connections.get((url, script))
        if sg is None:
            sg = FACTORY(url, script, secret(KEY).strip())
            _connections[(url, script)] = sg
        return sg


def clear() -> None:
    with _lock:
        _connections.clear()


# ---- the handle ------------------------------------------------------------------------------------------------


def project_of(handle: Any) -> dict[str, Any] | None:
    if not isinstance(handle, Mapping):
        return None
    project = handle.get("project")
    return dict(project) if isinstance(project, Mapping) and project.get("id") is not None else None


def site_of_handle(handle: Any) -> str:
    return str(handle.get("site") or "") if isinstance(handle, Mapping) else ""


def schema_key(site: str, project: Mapping[str, Any] | None) -> str:
    return f"{site}/{project['id'] if project else 'site'}"


def project_ref(project: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Just {type, id} for sending to Flow Production Tracking."""
    return {"type": "Project", "id": project["id"]} if project and project.get("id") is not None else None
