"""Flow Session: `Shotgun(url, script_name=, api_key=)` from secrets, and the project every wired node works in.

- The site and script come from Settings > API Keys & Secrets. Nothing secret leaves this node.
- "Load entity types" reads the site's active projects (`sg.find("Project", ...)`) and the picked project's entity
  types with their display names (`sg.schema_entity_read(project_entity=)`), so `CustomEntity01` shows as "Set".
- Each time it runs, it starts a new run in the kit's run registry: a fresh run token and the run's write total
  (`run limit`, default 50). Downstream write nodes reserve their writes from it. Flow Production Tracking keeps no live state
  between calls, so nothing is held open and no end-of-run listener is needed: single-node runs work too.
"""

from __future__ import annotations

from typing import Any

from flow_tracking import client, schema
from flow_tracking._kit.run import DEFAULT_RUN_TOTAL, parse_write_projects
from flow_tracking._kit.session import REGISTRY, handle_fields
from flow_tracking.base import SESSION, FlowNode, secret
from griptape_nodes.exe_types.core_types import Parameter, ParameterMode
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.exe_types.param_types.parameter_string import ParameterString
from griptape_nodes.traits.options import Options

PROJECT = "project"
PROJECTS_META = "flow_projects"  # {name: id} of the picked project only: settings and ids
TYPES_NOTE = "types_note"


class FlowSession(FlowNode):
    """Connect to Flow Production Tracking with the site's script key and pick a project. Wire sg into every Flow node."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        self._projects: dict[str, int] = {}
        super().__init__(name, metadata)
        saved = list((self.metadata.get(PROJECTS_META) or {}).keys())
        self.add_parameter(
            Parameter(
                name=PROJECT,
                type="str",
                input_types=["str", "dict", "json", "any"],
                default_value="",
                tooltip="The project every wired node reads from and writes to. Load entity types lists the site's "
                "active projects; you can also type a name or wire a Project entity.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={Options(choices=saved or [""], allow_custom=True, show_search=True)},
            )
        )
        self.add_parameter(
            ParameterString(
                name="writes_allowed_in",
                default_value="",
                tooltip="Where writes are allowed: the SHOTGRID_WRITE_PROJECTS secret, if set, narrows writes to "
                "these projects on top of the session's project.",
                allow_input=False,
                allow_output=False,
                display_name="writes allowed in",
                settable=False,
            )
        )
        self.add_button(
            "load_entity_types",
            "Load entity types",
            "Read the site's projects and this project's entity types (schema_entity_read). Fields load per node.",
            lambda button, details: self.on_button(self.load_entity_types),  # noqa: ARG005
        )
        self.add_note(TYPES_NOTE)
        self.add_parameter(
            ParameterInt(
                name="run_limit",
                default_value=DEFAULT_RUN_TOTAL,
                tooltip="Most writes all nodes together may make in one run. execute stops before going over.",
                allow_output=False,
            )
        )
        self.add_parameter(
            Parameter(
                name=SESSION,
                type="json",
                output_type="json",
                tooltip="Wire into every Flow node: the site, project and this run. No secrets.",
                allowed_modes={ParameterMode.OUTPUT},
                ui_options={"hide_property": True},
            )
        )
        self.finish_init()
        self._show_write_projects()
        self._refresh()

    # ---- what's picked -------------------------------------------------------------------------------------------

    def _site(self) -> str:
        return client.site_of(secret(client.URL)) if secret(client.URL) else ""

    def _picked(self) -> dict[str, Any] | None:
        """The picked project as {type, id, name}, from what's known without calling Flow Production Tracking. None if unknown."""
        value = self.get_parameter_value(PROJECT)
        if isinstance(value, dict) and value.get("id") is not None:
            return {"type": "Project", "id": int(value["id"]), "name": str(value.get("name") or "")}
        name = str(value or "").strip()
        if not name:
            return None
        if name.isdigit():
            return {"type": "Project", "id": int(name), "name": ""}
        known = {**(self.metadata.get(PROJECTS_META) or {}), **self._projects}
        if name in known:
            return {"type": "Project", "id": int(known[name]), "name": name}
        return None

    def _resolve(self, sg: Any) -> dict[str, Any]:
        """The picked project, checked against Flow Production Tracking (one find_one)."""
        value = self.get_parameter_value(PROJECT)
        picked = self._picked()
        if picked is not None:
            row = sg.find_one("Project", [["id", "is", picked["id"]]], ["name"])
        else:
            name = str(value or "").strip()
            if not name:
                raise RuntimeError("Pick a project. Load entity types lists the site's active projects.")
            row = sg.find_one("Project", [["name", "is", name]], ["name"])
        if not row:
            raise RuntimeError(f"No project {value!r} on {self._site()}. Load entity types to list the projects.")
        project = {"type": "Project", "id": int(row["id"]), "name": str(row.get("name") or "")}
        self.metadata[PROJECTS_META] = {project["name"]: project["id"]}
        return project

    def _handle(self, project: dict[str, Any] | None, run: dict[str, str] | None = None) -> dict[str, Any]:
        site = self._site()
        return {
            "site": site,
            "project": project,
            "schema_key": client.schema_key(site, project),
            "write_projects": parse_write_projects(secret(client.WRITE_PROJECTS)),
            **(run or {}),
        }

    def _publish(self, handle: dict[str, Any]) -> None:
        """Set sg now, so wired nodes see the site and project while you edit, before anything runs."""
        self.emit(SESSION, handle)
        try:
            from griptape_nodes.retained_mode.events.parameter_events import SetParameterValueRequest
            from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

            if GriptapeNodes.ObjectManager().attempt_get_object_by_name(self.name) is self:
                GriptapeNodes.handle_request(
                    SetParameterValueRequest(node_name=self.name, parameter_name=SESSION, value=handle)
                )
        except Exception:  # noqa: BLE001, S110 - no engine (unit tests)
            pass

    def _show_write_projects(self) -> None:
        allowed = parse_write_projects(secret(client.WRITE_PROJECTS))
        text = f"{', '.join(allowed)} ({client.WRITE_PROJECTS})" if allowed else "the session's project"
        self.parameter_values["writes_allowed_in"] = text

    def _refresh(self) -> None:
        missing = client.missing_secrets(secret)
        if missing:
            self.show("warning", client.missing_message(missing), "Not connected")
            return
        picked = self._picked()
        if picked is None and not self.get_parameter_value(PROJECT):
            self.show("info", f"Pick a project on {self._site()}. Load entity types lists them.")
            return
        if picked is not None and not self._building:
            self._publish(self._handle(picked))
        self.show("info", f"{self._site()} · {self.get_parameter_value(PROJECT)}. Runs connect and check the project.")

    # ---- the button ----------------------------------------------------------------------------------------------

    def load_entity_types(self) -> str:
        sg = client.connect(secret)
        rows = sg.find("Project", [["archived", "is", False]], ["name"]) or []
        self._projects = {str(r["name"]): int(r["id"]) for r in rows if r.get("name")}
        self.set_choices(PROJECT, sorted(self._projects, key=str.casefold))
        picked = self._picked()
        if picked is None:
            return f"{len(self._projects)} projects on {self._site()}. Pick one, then load its entity types."
        self.metadata[PROJECTS_META] = {picked["name"] or str(picked["id"]): picked["id"]}
        types = schema.load_entity_types(sg, self._site(), picked)
        custom = {code: name for code, name in types.items() if code.startswith("CustomEntity")}
        renamed = ", ".join(f"{code} = {name}" for code, name in list(custom.items())[:3])
        note = f"{len(types)} entity types, {len(custom)} custom{f' ({renamed})' if renamed else ''}. Fields load per node."
        self.set_note(TYPES_NOTE, note)
        self._publish(self._handle(picked))
        return f"{len(self._projects)} projects; {picked['name'] or picked['id']}: {note}"

    # ---- hooks ---------------------------------------------------------------------------------------------------

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if parameter.name == PROJECT and not self._building:
            self._refresh()

    def execute(self) -> tuple[str, str]:
        missing = client.missing_secrets(secret)
        if missing:
            raise RuntimeError(client.missing_message(missing))
        sg = client.connect(secret)
        project = self._resolve(sg)
        site = self._site()
        limit = self.get_parameter_value("run_limit")
        context = REGISTRY.start_run(
            f"{site}/{project['id']}/{self.name}",
            total=DEFAULT_RUN_TOTAL if limit is None else int(limit),
            session_label=self.name,
        )
        handle = self._handle(project, handle_fields(context))
        self._show_write_projects()
        self.emit(SESSION, handle)
        api = ".".join(str(v) for v in (getattr(sg, "server_info", None) or {}).get("version", [])[:2])
        return (
            "success",
            f"Connected to {site}{f' · API {api}' if api else ''} · {project['name']} "
            f"({project['id']}). Run {context.token}, {context.budget.total} writes allowed.",
        )
