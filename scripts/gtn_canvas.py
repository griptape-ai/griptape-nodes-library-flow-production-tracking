"""Helpers for the workflow scripts: an in-process engine with the standard and Flow Production Tracking libraries,
and a small builder that places nodes, Notes and wires through engine requests, the way the editor does.

Used by scripts/build_workflows.py (writes workflows/*.py) and scripts/run_workflows.py (`make workflows`).
Run both in the workflows environment (Python 3.12 with the standard library's dependencies):

    UV_PROJECT_ENVIRONMENT=.venv-workflows env -u VIRTUAL_ENV uv run --python 3.12 \\
        --with <standard library checkout> python scripts/build_workflows.py

`isolate()` must run before griptape_nodes is imported: it points the engine's config, data, state and workspace at a
temp dir, so ~/.config/griptape_nodes is never written.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "flow_production_tracking" / "griptape_nodes_library.json"
STANDARD = Path(
    os.environ.get(
        "GTN_STANDARD_LIBRARY",
        Path.home() / "work/GriptapeNodesDev/libraries/griptape-nodes-library-standard/griptape_nodes_library.json",
    )
)
SG = "Flow Production Tracking Library"
STD = "Griptape Nodes Library"
ENV_FILE = Path.home() / ".config/griptape_nodes/.env"


def isolate(prefix: str = "flow-workflows-") -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    for key, sub in (
        ("GTN_ENGINE_CONFIG_DIR", "config"),
        ("GTN_ENGINE_DATA_DIR", "data"),
        ("GTN_ENGINE_STATE_DIR", "state"),
        ("GTN_CONFIG_WORKSPACE_DIRECTORY", "workspace"),
        ("FLOW_NODES_CACHE_DIR", "cache"),
    ):
        os.environ[key] = str(tmp / sub)
        (tmp / sub).mkdir(parents=True, exist_ok=True)
    return tmp


def load_secrets(prefixes: tuple[str, ...] = ("SHOTGRID_", "GT_CLOUD_API_KEY")) -> None:
    """Secrets from the user's Griptape Nodes .env into this process's environment. Never printed."""
    for line in ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []:
        if line.startswith(prefixes) and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    # Writes only in the test project, whatever the .env says.
    os.environ["SHOTGRID_WRITE_PROJECTS"] = test_project()


def test_project() -> str:
    """The project the scripts run and write in: FLOW_TEST_PROJECT (a project name). Required, so nothing is
    written to a project by accident."""
    name = os.environ.get("FLOW_TEST_PROJECT", "").strip()
    if not name:
        msg = "Set FLOW_TEST_PROJECT to the name of a sandbox project the scripts may write in."
        raise SystemExit(msg)
    return name


def engine() -> Any:
    from griptape_nodes.retained_mode.engine import current_engine
    from griptape_nodes.retained_mode.events.library_events import RegisterLibraryFromFileRequest

    eng = current_engine()
    for path in (STANDARD, LIBRARY):
        result = eng.handle_request(RegisterLibraryFromFileRequest(file_path=str(path)))
        if not result.succeeded():
            msg = f"library {path} didn't register: {getattr(result, 'result_details', '')}"
            raise RuntimeError(msg)
    return eng


def obj(name: str) -> Any:
    from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

    return GriptapeNodes.ObjectManager().attempt_get_object_by_name(name)


class Canvas:
    """One workflow being built: nodes at grid positions, values, wires, Notes."""

    def __init__(self, eng: Any, workflow: str) -> None:
        from griptape_nodes.retained_mode.events.flow_events import CreateFlowRequest

        self.eng = eng
        self.workflow = workflow
        eng.context_manager.push_workflow(workflow_name=workflow)
        result = eng.handle_request(
            CreateFlowRequest(parent_flow_name=None, flow_name="ControlFlow_1", set_as_new_context=True)
        )
        self.flow = result.flow_name
        self.problems: list[str] = []

    def _check(self, result: Any, what: str) -> Any:
        if not result.succeeded():
            self.problems.append(f"{what}: {getattr(result, 'result_details', '')}"[:400])
        return result

    def node(
        self,
        node_type: str,
        name: str,
        x: float,
        y: float,
        *,
        library: str = SG,
        width: int | None = None,
        height: int | None = None,
        **values: Any,
    ) -> str:
        from griptape_nodes.retained_mode.events.node_events import CreateNodeRequest

        metadata: dict[str, Any] = {"position": {"x": x, "y": y}}
        if width or height:
            metadata["size"] = {"width": width or 400, "height": height or 300}
        result = self._check(
            self.eng.handle_request(
                CreateNodeRequest(node_type=node_type, specific_library_name=library, node_name=name, metadata=metadata)
            ),
            f"create {node_type} {name}",
        )
        made = getattr(result, "node_name", name)
        for parameter, value in values.items():
            self.set(made, parameter, value)
        return made

    def note(self, name: str, text: str, x: float, y: float, width: int = 460, height: int = 220) -> str:
        return self.node("Note", name, x, y, library=STD, width=width, height=height, note=text.strip())

    def set(self, node: str, parameter: str, value: Any) -> None:
        from griptape_nodes.retained_mode.events.parameter_events import SetParameterValueRequest

        self._check(
            self.eng.handle_request(SetParameterValueRequest(node_name=node, parameter_name=parameter, value=value)),
            f"set {node}.{parameter}",
        )

    def wire(self, source: str, output: str, target: str, input_: str) -> None:
        from griptape_nodes.retained_mode.events.connection_events import CreateConnectionRequest

        self._check(
            self.eng.handle_request(
                CreateConnectionRequest(
                    source_node_name=source,
                    source_parameter_name=output,
                    target_node_name=target,
                    target_parameter_name=input_,
                )
            ),
            f"wire {source}.{output} -> {target}.{input_}",
        )

    def order_rows(self, node: str, rows: list[str]) -> None:
        """Find's order rows: one ChoiceList row per "field direction"."""
        order = obj(node).get_parameter_by_name("order")
        for text in rows:
            row = order.add_child_parameter()
            self.set(node, row.name, text)

    def tooltip(self, node: str, parameter: str, text: str) -> None:
        """A workflow-specific tooltip on a parameter the workflow relies on."""
        from griptape_nodes.retained_mode.events.parameter_events import AlterParameterDetailsRequest

        self._check(
            self.eng.handle_request(
                AlterParameterDetailsRequest(parameter_name=parameter, node_name=node, tooltip=text)
            ),
            f"tooltip {node}.{parameter}",
        )

    def foreach(self, name: str, x: float, y: float, end_x: float, end_y: float) -> tuple[str, str]:
        """A ForEach start node; the engine makes and connects its end node. Returns (start, end)."""
        start = self.node("ForEachStartNode", name, x, y, library=STD)
        node = obj(start)
        end = getattr(getattr(node, "end_node", None), "name", None) or f"{name} End"
        from griptape_nodes.retained_mode.events.node_events import SetNodeMetadataRequest

        self._check(
            self.eng.handle_request(
                SetNodeMetadataRequest(node_name=end, metadata={"position": {"x": end_x, "y": end_y}})
            ),
            f"place {end}",
        )
        return start, end

    def save(self, file_name: str) -> Path:
        from griptape_nodes.retained_mode.events.workflow_events import SaveWorkflowRequest

        result = self._check(self.eng.handle_request(SaveWorkflowRequest(file_name=file_name)), f"save {file_name}")
        return Path(result.file_path)
