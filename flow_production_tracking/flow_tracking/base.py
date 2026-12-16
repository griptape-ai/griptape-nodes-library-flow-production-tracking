"""What every Flow node shares: the `sg` session input, the status line, running, and the write path.

Every NOW write goes through `FlowNode.write_now`:

1. the run's context from the Session's handle (`REGISTRY.for_handle`), for the run budget and token;
2. re-run memory: same inputs as the last finished writes -> reuse those ids (`check_rerun`), unless "write again";
3. `WriteGuard.check_count`: max writes on this node, then the run's total;
4. the change record: a "planned" line before each call, then "done" or "failed".
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flow_tracking import client, schema
from flow_tracking._kit import record as kit_record
from flow_tracking._kit.declare import set_trait_choices
from flow_tracking._kit.errors import KitError, RerunError
from flow_tracking._kit.record import ChangeIndex, ChangeRecord, node_key
from flow_tracking._kit.rerun import Reuse, check_rerun, fingerprint
from flow_tracking._kit.run import RunMode, WriteGuard, parse_write_projects
from flow_tracking._kit.session import REGISTRY, RunContext
from flow_tracking._kit.status import status_text
from flow_tracking.labels import LABELS
from griptape_nodes.exe_types.core_types import (
    NodeMessageResult,
    Parameter,
    ParameterGroup,
    ParameterList,
    ParameterMessage,
    ParameterMode,
)
from griptape_nodes.exe_types.node_types import AsyncResult, SuccessFailureNode
from griptape_nodes.exe_types.param_types.parameter_bool import ParameterBool
from griptape_nodes.exe_types.param_types.parameter_button import ParameterButton
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.traits.multi_options import MultiOptions
from griptape_nodes.traits.options import Options

LIBRARY = "Flow Production Tracking Library"
SESSION = "sg"
STATUS = "flow_status"
WRITE_GROUP = "Write"
NOT_WIRED = "Wire a Flow Session's sg output into sg."

#: Types offered before Session's "Load entity types" has run.
DEFAULT_TYPES = (
    "Shot",
    "Asset",
    "Sequence",
    "Episode",
    "Task",
    "Version",
    "Note",
    "PublishedFile",
    "Playlist",
    "Cut",
    "CutItem",
    "Project",
    "HumanUser",
    "Attachment",
)

PIN = {ParameterMode.INPUT, ParameterMode.PROPERTY}


def _outputs_dir() -> Path:
    try:
        return kit_record.resolve_outputs_dir()
    except Exception:  # noqa: BLE001 - no engine (scripts, tests): a temp dir keeps the record somewhere
        return Path(tempfile.gettempdir()) / "griptape-nodes-flow-outputs"


#: Where change records and downloads go. Tests point it at a temp dir.
OUTPUTS: Callable[[], Path] = _outputs_dir

#: Where secrets come from. Tests replace it.
SECRETS: Callable[[str], str] = client.engine_secret


def secret(key: str) -> str:
    return SECRETS(key)


def workflow_name() -> str:
    """The open workflow's name, asked through a request (a node mustn't use the ContextManager while it runs)."""
    try:
        from griptape_nodes.retained_mode.events.context_events import (
            GetWorkflowContextRequest,
            GetWorkflowContextSuccess,
        )
        from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

        result = GriptapeNodes.handle_request(GetWorkflowContextRequest())
        if isinstance(result, GetWorkflowContextSuccess):
            return result.workflow_name or ""
    except Exception:  # noqa: BLE001 - no engine
        pass
    return ""


class ChoiceList(ParameterList):
    """A list whose rows each get their own dropdown of `choices` (typed values allowed)."""

    def __init__(self, *, choices: Sequence[str] = (), **kwargs: Any) -> None:
        self._choices = [c for c in choices if c]
        super().__init__(**kwargs)

    @property
    def choices(self) -> list[str]:
        return list(self._choices)

    def set_choices(self, choices: Sequence[str]) -> None:
        self._choices = [c for c in choices if c]
        for row in self.get_child_parameters():
            self._give_dropdown(row)

    def add_child(self, child: Any) -> None:
        super().add_child(child)
        if isinstance(child, Parameter):
            self._give_dropdown(child)

    def _give_dropdown(self, row: Parameter) -> None:
        if row.find_elements_by_type(Options):
            set_trait_choices(row, self._choices)
        else:
            row.add_trait(Options(choices=list(self._choices) or [""], allow_custom=True, show_search=True))


@dataclass
class Planned:
    """One call a write node will make: what the record's planned line says, and what to call."""

    entity_type: str
    ids: list[Any] = field(default_factory=list)
    old: Any = None
    new: Any = None
    call: Callable[[], Any] | None = None
    result_ids: Callable[[Any], list[Any]] = lambda result: []  # noqa: E731
    #: How many writes this call counts as against max writes and the run total (an sg.batch counts its requests).
    weight: int = 1


@dataclass
class WriteResult:
    results: list[Any]
    reuse: Reuse | None = None
    record: Path | None = None


class FlowNode(SuccessFailureNode):
    """Base for the six nodes. Subclasses build their parameters, then call `finish_init()`."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        self._wired: set[str] = set()
        self._building = True
        self.calls: list[str] = []
        super().__init__(name, metadata)
        self.add_node_element(ParameterMessage(name=STATUS, variant="info", value="", markdown=False, hide=True))

    def finish_init(self) -> None:
        self._create_status_parameters(
            result_details_tooltip="What the last run did, or why it stopped.",
            result_details_placeholder="",
        )
        self.hide_parameter_by_name(["was_successful", "result_details"])
        self.status_component.get_parameter_group().update_ui_options_key("hide", True)
        self._building = False

    # ---- parameters ---------------------------------------------------------------------------------------------

    def add_session_input(self) -> None:
        self.add_parameter(
            Parameter(
                name=SESSION,
                type="json",
                input_types=["json", "dict", "any"],
                default_value=None,
                tooltip="Wire in Flow Session's sg output: the site and project this node works in.",
                allowed_modes={ParameterMode.INPUT},
                ui_options={"hide_property": True},
            )
        )

    def add_choice(
        self,
        name: str,
        choices: Sequence[str],
        default: str,
        tooltip: str,
        *,
        custom: bool = False,
        pin: bool = True,
        parent: str | None = None,
    ) -> Parameter:
        parameter = Parameter(
            name=name,
            type="str",
            input_types=["str", "any"],
            default_value=default,
            tooltip=tooltip,
            allowed_modes=set(PIN) if pin else {ParameterMode.PROPERTY},
            traits={Options(choices=list(choices) or [""], allow_custom=custom, show_search=custom)},
        )
        if parent:
            parameter.parent_element_name = parent
        self.add_parameter(parameter)
        return parameter

    def add_entity_type(self, default: str = "Shot") -> None:
        self.add_choice(
            "entity_type",
            DEFAULT_TYPES,
            default,
            "The Flow Production Tracking entity type, e.g. Shot, Version, CustomEntity01. Session's Load entity types fills the list.",
            custom=True,
        )

    def add_button(self, name: str, label: str, tooltip: str, on_click: Callable[..., Any]) -> None:
        self.add_parameter(
            ParameterButton(
                name=name,
                label=label,
                icon="refresh-cw",
                variant="secondary",
                full_width=True,
                tooltip=tooltip,
                on_click=on_click,
                hide_label=True,
            )
        )

    def add_note(self, name: str, text: str = "") -> None:
        self.add_node_element(ParameterMessage(name=name, variant="none", value=text, markdown=False, hide=not text))

    def set_note(self, name: str, text: str, variant: str = "none") -> None:
        note = self.get_element_by_name_and_type(name, ParameterMessage)
        if isinstance(note, ParameterMessage):
            note.variant = variant  # type: ignore[assignment]
            note.value = text
            note.hide = not text

    def add_output(self, name: str, tooltip: str, type_: str = "json", *, hide_property: bool = True) -> None:
        self.add_parameter(
            Parameter(
                name=name,
                type=type_,
                output_type=type_,
                default_value=None,
                tooltip=tooltip,
                allowed_modes={ParameterMode.OUTPUT},
                ui_options={"hide_property": hide_property},
            )
        )

    def add_write_group(self, offered: Sequence[RunMode], *, one_per_item: bool = True) -> None:
        """run, max writes, one per item, write again, in that order (tests/test_layout.py checks it). New write nodes
        start on dry run (rule 1). Batch has nothing to fan out, so it leaves one per item out."""
        self.add_node_element(ParameterGroup(name=WRITE_GROUP, collapsed=False, ui_options={"display_name": "Write"}))
        self.add_choice(
            "run",
            LABELS.choices(offered),
            LABELS.default,
            "dry run: show the calls, write nothing. execute: make the calls now, one at a time. "
            "batch: output them as sg.batch requests for Flow Batch.",
            parent=WRITE_GROUP,
        )
        for parameter in (
            ParameterInt(
                name="max_writes",
                default_value=10,
                tooltip="execute stops before writing when it would make more calls than this.",
                allow_output=False,
            ),
            ParameterBool(
                name="one_per_item",
                default_value=False,
                tooltip="A list wired into a single-value input makes one write per item. Off: a list is an error.",
                allow_output=False,
            ),
            ParameterBool(
                name="write_again",
                default_value=False,
                tooltip="execute remembers what it made. With the same inputs it reuses those records; "
                "turn this on to write again anyway.",
                allow_output=False,
            ),
        ):
            if parameter.name == "one_per_item" and not one_per_item:
                continue
            parameter.parent_element_name = WRITE_GROUP
            self.add_parameter(parameter)

    def set_run_choices(self, offered: Sequence[RunMode]) -> None:
        """Change what `run` offers (Update's revive has no batch). A value it no longer offers goes to dry run."""
        parameter = self.get_parameter_by_name("run")
        if parameter is None:
            return
        choices = LABELS.choices(offered)
        set_trait_choices(parameter, choices)
        current = self.get_parameter_value("run")
        try:
            LABELS.parse(current, offered, self.name)
        except KitError:
            self.set_parameter_value("run", LABELS.default)

    def set_choices(self, name: str, choices: Sequence[str], *, keep_current: bool = True) -> None:
        parameter = self.get_parameter_by_name(name)
        if parameter is None:
            return
        if isinstance(parameter, ChoiceList):
            parameter.set_choices(choices)
            return
        choices = list(choices)
        current = self.get_parameter_value(name)
        if keep_current and isinstance(current, str) and current and current not in choices:
            choices = [current, *choices]
        set_trait_choices(parameter, choices)

    def choices_of(self, name: str) -> list[str]:
        parameter = self.get_parameter_by_name(name)
        if isinstance(parameter, ChoiceList):
            return parameter.choices
        traits = parameter.find_elements_by_type(Options) or parameter.find_elements_by_type(MultiOptions)
        return list(traits[0].choices) if traits else []

    # ---- the session ---------------------------------------------------------------------------------------------

    def handle(self) -> dict[str, Any] | None:
        value = self.get_parameter_value(SESSION)
        if isinstance(value, Mapping) and value.get("site"):
            self.metadata["flow_handle"] = {k: value.get(k) for k in ("site", "project", "schema_key")}
            return dict(value)
        saved = self.metadata.get("flow_handle")
        return dict(saved) if isinstance(saved, Mapping) else None

    def require_handle(self) -> dict[str, Any]:
        handle = self.get_parameter_value(SESSION)
        if not isinstance(handle, Mapping) or not handle.get("site"):
            raise RuntimeError(NOT_WIRED)
        return dict(handle)

    def site(self) -> str:
        return client.site_of_handle(self.handle())

    def project(self) -> dict[str, Any] | None:
        return client.project_of(self.handle())

    def project_id(self) -> Any:
        project = self.project()
        return project["id"] if project else None

    def sg(self) -> Any:
        return client.connect(secret)

    def entity_type_choices(self) -> list[str]:
        types = schema.cached_entity_types(self.site(), self.project_id()) if self.site() else {}
        if not types:
            return list(DEFAULT_TYPES)
        return [schema.type_label(code, display) for code, display in types.items()]

    def entity_type(self) -> str:
        return schema.type_code(self.get_parameter_value("entity_type"))

    def cached_type(self, entity_type: str | None = None) -> tuple[Any, str]:
        return schema.cached_fields(self.site(), self.project_id(), entity_type or self.entity_type())

    def loaded_text(self, entity_type: str | None = None) -> str:
        entity_type = entity_type or self.entity_type()
        spec, loaded_at = self.cached_type(entity_type)
        if spec is None:
            return f"{entity_type} fields not loaded: values not checked" if entity_type else ""
        return f"{entity_type} · {len(spec.fields)} fields · {schema.ago(loaded_at)}"

    def load_type(self, entity_type: str | None = None) -> Any:
        """The load button: `schema_field_read` for this node's type, into the shared cache."""
        handle = self.require_handle()
        entity_type = entity_type or self.entity_type()
        if not entity_type:
            raise RuntimeError("Pick an entity_type first.")
        return schema.load_fields(self.sg(), handle["site"], client.project_of(handle), entity_type)

    # ---- status --------------------------------------------------------------------------------------------------

    def show(self, variant: str, text: str, title: str | None = None) -> None:
        message = self.get_element_by_name_and_type(STATUS, ParameterMessage)
        if isinstance(message, ParameterMessage):
            message.variant = variant  # type: ignore[assignment]
            message.title = title
            message.value = text
            message.hide = not text

    def status_text(self) -> str:
        message = self.get_element_by_name_and_type(STATUS, ParameterMessage)
        return str(message.value or "") if isinstance(message, ParameterMessage) else ""

    def on_button(self, action: Callable[[], str]) -> NodeMessageResult | None:
        try:
            text = action()
            if text:
                self.show("info", text)
        except Exception as e:  # noqa: BLE001 - shown on the node
            self.show("error", str(e), "Load failed")
        return None

    # ---- wires ---------------------------------------------------------------------------------------------------

    def after_incoming_connection(
        self, source_node: Any, source_parameter: Parameter, target_parameter: Parameter
    ) -> None:
        super().after_incoming_connection(source_node, source_parameter, target_parameter)
        self._wired.add(target_parameter.name)
        self.wires_changed(target_parameter.name, wired=True)

    def after_incoming_connection_removed(
        self, source_node: Any, source_parameter: Parameter, target_parameter: Parameter
    ) -> None:
        super().after_incoming_connection_removed(source_node, source_parameter, target_parameter)
        self._wired.discard(target_parameter.name)
        self.wires_changed(target_parameter.name, wired=False)

    def wires_changed(self, name: str, *, wired: bool) -> None:
        """Override to react to a wire on one of this node's inputs."""

    # ---- running -------------------------------------------------------------------------------------------------

    def process(self) -> AsyncResult[None]:
        yield lambda: self.run_node()

    def run_node(self) -> None:
        self._clear_execution_status()
        self.calls = []
        try:
            variant, text = self.execute()
            text = status_text(text, self.calls)
            self._set_status_results(was_successful=True, result_details=text)
            self.show(variant, text)
        except Exception as e:
            text = status_text(str(e), self.calls)
            self._set_status_results(was_successful=False, result_details=f"FAILURE: {text}")
            self.show("error", text, "Stopped")
            self._handle_failure_exception(e)

    def set_calls(self, text: str | list[str]) -> None:
        """The exact calls this run made or would make. They go under the outcome in the status panel
        (flow_tracking._kit.status.status_text), not to an output."""
        lines = text if isinstance(text, list) else str(text or "").splitlines()
        self.calls = [line for line in lines if line.strip()]

    def execute(self) -> tuple[str, str]:
        """Do the node's work; return (status variant, status text). Raise to stop with the message."""
        raise NotImplementedError

    def emit(self, name: str, value: Any) -> None:
        self.parameter_output_values[name] = value
        try:
            self.publish_update_to_parameter(name, value)
        except Exception:  # noqa: BLE001, S110 - no engine (unit tests)
            pass

    # ---- writing -------------------------------------------------------------------------------------------------

    def run_mode(self, offered: Sequence[RunMode]) -> RunMode:
        return LABELS.parse(self.get_parameter_value("run"), offered, self.name)

    def guard(self, mode: RunMode, handle: Mapping[str, Any]) -> WriteGuard:
        max_writes = self.get_parameter_value("max_writes")
        return WriteGuard(
            node=self.name,
            mode=mode,
            labels=LABELS,
            max_writes=10 if max_writes is None else int(max_writes),
            session_project=client.project_of(handle),
            allowed_projects=parse_write_projects(secret(client.WRITE_PROJECTS)),
        )

    def write_now(
        self,
        *,
        handle: Mapping[str, Any],
        guard: WriteGuard,
        call: str,
        inputs: Mapping[str, Any],
        planned: Iterable[Planned],
        count: int | None = None,
        reuse_fields: Sequence[str] | None = None,
    ) -> WriteResult:
        """Make the planned calls now, one at a time, through re-run memory, the limits and the change record.

        The fingerprint covers the site and the Session's project as well as `inputs`, so the same inputs on another
        site or project write again. With `reuse_fields`, a re-run reads the records it reuses back with those
        fields (one sg.find per entity type), so its results look like a first run's, not just {type, id}.
        """
        planned = list(planned)
        context: RunContext = REGISTRY.for_handle(handle)
        key = node_key(workflow_name(), self.name)
        base = OUTPUTS()
        scope = {"site": client.site_of_handle(handle), "project": client.project_of(handle)}
        fp = fingerprint(call, inputs, scope=scope)
        reuse = check_rerun(ChangeIndex(base), key, fp, write_again=bool(self.get_parameter_value("write_again")))
        if reuse is not None:
            results = list(reuse.entities)
            if reuse_fields is not None:
                results = self._read_back(reuse, list(reuse_fields))
            return WriteResult(results=results, reuse=reuse)
        writes = sum(item.weight for item in planned) if count is None else count
        guard.check_count(writes, call=f"{call} calls" if count is None else "writes", budget=context.budget)
        record = ChangeRecord(base, context.token, tracker="shotgrid")
        record.begin(key, fp)
        results: list[Any] = []
        for i, item in enumerate(planned):
            seq = record.planned(
                node=self.name,
                call=call,
                entity_type=item.entity_type,
                ids=item.ids,
                old=item.old,
                new=item.new,
                node_key=key,
                fingerprint=fp,
            )
            try:
                result = item.call() if item.call else None
            except Exception as e:
                record.failed(seq, e)
                # Give back only what wasn't written: the calls before this one did write.
                context.budget.release(max(writes - sum(p.weight for p in planned[:i]), 0))
                made = f" {i} of {len(planned)} calls finished before it." if i else ""
                msg = f"{call} {i + 1} of {len(planned)} failed: {e}.{made} See {record.path}."
                raise RuntimeError(msg) from e
            record.done(seq, ids=item.result_ids(result) or item.ids, new=result if isinstance(result, dict) else None)
            results.append(result)
        return WriteResult(results=results, record=record.path)

    def _read_back(self, reuse: Reuse, fields: list[str]) -> list[dict[str, Any]]:
        """The reused records as they are now, in the order they were made: one sg.find per entity type."""
        by_type: dict[str, list[Any]] = {}
        for entity in reuse.entities:
            by_type.setdefault(str(entity["type"]), []).append(entity["id"])
        sg = self.sg()
        found: dict[tuple[str, Any], dict[str, Any]] = {}
        for entity_type, ids in by_type.items():
            for row in sg.find(entity_type, [["id", "in", ids]], fields) or []:
                found[(entity_type, row["id"])] = dict(row)
        missing = [e for e in reuse.entities if (str(e["type"]), e["id"]) not in found]
        if missing:
            gone = ", ".join(f"{e['type']} {e['id']}" for e in missing)
            msg = (
                f"The last run with these inputs (run {reuse.run}) made {gone}, which can't be found now (retired, or "
                "not visible to this script). Nothing was written. Revive them, or turn on write again to make new "
                "ones."
            )
            raise RerunError(msg)
        return [found[(str(e["type"]), e["id"])] for e in reuse.entities]
