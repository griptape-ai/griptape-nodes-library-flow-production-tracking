"""Flow Batch: `sg.batch(requests)`, the create, update and delete requests of write nodes set to batch.

All requests go in one transaction: they all land or none do. `sg.batch` can't pass an id from one request to the
next, so a request that refers to a pending entity (a record another node will only make when it executes) is
refused, naming the node to execute first. That check runs on dry run too.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flow_tracking._kit.errors import WriteRefused
from flow_tracking._kit.pending import find_pending, pending_node
from flow_tracking._kit.run import RunMode
from flow_tracking.base import FlowNode, Planned
from flow_tracking.create import has_project_field
from flow_tracking.labels import LABELS
from flow_tracking.values import as_list, call_text, parse_json_text, plural
from griptape_nodes.exe_types.core_types import ParameterList, ParameterMode

OFFERED = (RunMode.DRY, RunMode.NOW)
REQUEST_KEYS = {
    "create": ("request_type", "entity_type", "data", "return_fields"),
    "update": ("request_type", "entity_type", "entity_id", "data", "multi_entity_update_modes"),
    "delete": ("request_type", "entity_type", "entity_id"),
}


def flatten(values: Any) -> list[Any]:
    out: list[Any] = []
    for value in as_list(parse_json_text(values)):
        value = parse_json_text(value)
        if isinstance(value, list):
            out.extend(flatten(value))
        elif value not in (None, ""):
            out.append(value)
    return out


def check_request(i: int, request: Any) -> list[str]:
    where = f"request {i}"
    if not isinstance(request, Mapping):
        return [f"{where}: a request is a dict with request_type and entity_type, got {request!r}."]
    kind = request.get("request_type")
    if kind not in REQUEST_KEYS:
        return [f"{where}: request_type must be create, update or delete, got {kind!r}."]
    problems = []
    if not isinstance(request.get("entity_type"), str) or not request["entity_type"]:
        problems.append(f"{where}: entity_type must be a Flow Production Tracking entity type.")
    if kind in ("create", "update") and not isinstance(request.get("data"), Mapping):
        problems.append(f"{where} ({kind}): data must be a dict of field code -> value.")
    if kind in ("update", "delete") and request.get("entity") is None:
        entity_id = request.get("entity_id")
        if not isinstance(entity_id, int) or isinstance(entity_id, bool):
            problems.append(f"{where} ({kind}): entity_id must be a record id, got {entity_id!r}.")
    return problems


def pending_refusal(i: int, request: Mapping[str, Any]) -> str | None:
    """Why a request can't go in a batch: it refers to a record another node hasn't made yet."""
    for entity in find_pending(dict(request)):
        node = pending_node(entity) or "the node that makes it"
        what = f"{request.get('request_type')} {request.get('entity_type')}"
        return (
            f"Refused: request {i} ({what}) needs the {entity.get('type', 'record')} that {node} will make, which only "
            f"exists after it runs. sg.batch can't pass ids between requests. {LABELS.now.capitalize()} "
            f"{node} first, then batch the requests that need it."
        )
    return None


def clean(request: Mapping[str, Any]) -> dict[str, Any]:
    """Only the keys sg.batch reads."""
    keys = REQUEST_KEYS[request["request_type"]]
    return {k: request[k] for k in keys if k in request and request[k] is not None}


class FlowBatch(FlowNode):
    """Send the requests from write nodes set to batch in one sg.batch call: all or nothing."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.add_parameter(
            ParameterList(
                name="requests",
                input_types=["list", "json", "dict", "any"],
                type="list",
                default_value=[],
                tooltip="Wire in the requests outputs of Create and Update nodes set to batch. Add a row per node.",
                allowed_modes={ParameterMode.INPUT},
            )
        )
        self.add_write_group(OFFERED, one_per_item=False)
        self.add_output("entity", "The first of entities.", "json")
        self.add_output("entities", "What sg.batch returned per request: the records made or changed.", "list")
        self.finish_init()

    def _requests(self) -> list[Any]:
        parameter = self.get_parameter_by_name("requests")
        values: list[Any] = []
        if isinstance(parameter, ParameterList):
            for row in parameter.get_child_parameters():
                values.append(self.get_parameter_value(row.name))
        own = self.get_parameter_value("requests")
        if not values and own:
            values.append(own)
        return flatten(values)

    def execute(self) -> tuple[str, str]:
        handle = self.require_handle()
        run = self.run_mode(OFFERED)
        guard = self.guard(run, handle)
        requests = self._requests()
        if not requests:
            raise RuntimeError("No requests. Wire the requests output of a Create or Update node set to batch.")
        problems = [p for i, r in enumerate(requests, start=1) for p in check_request(i, r)]
        if problems:
            raise RuntimeError("Not sent: " + " ".join(problems))
        for i, request in enumerate(requests, start=1):
            refusal = pending_refusal(i, request)
            if refusal:
                raise WriteRefused(refusal)
        cleaned = [clean(r) for r in requests]
        notes = []
        try:
            self._check_scope(guard, cleaned)
        except WriteRefused as e:
            if run is not RunMode.DRY:
                raise
            notes.append(f"{LABELS.now} would be refused: {e}")
        counts: dict[str, int] = {}
        for r in cleaned:
            key = f"{r['request_type']} {r['entity_type']}"
            counts[key] = counts.get(key, 0) + 1
        summary = ", ".join(f"{n} {k}" for k, n in counts.items())
        self.set_calls(call_text("sg.batch", cleaned))
        if run is RunMode.DRY:
            limit = guard.limit_note(len(cleaned), "batch requests")
            tail = " ".join([*notes, *([limit] if limit else [])])
            self.emit("entities", [])
            self.emit("entity", None)
            return "warning", (
                f"Dry run: sg.batch with {plural(len(cleaned), 'request')} ({summary}) in one transaction. Nothing "
                f"written.{f' {tail}' if tail else ''}"
            )
        sg = self.sg()

        def ids(results: Any) -> list[Any]:
            out = []
            for request, result in zip(cleaned, results or [], strict=False):
                if isinstance(result, Mapping) and "id" in result:
                    out.append({"type": result.get("type", request["entity_type"]), "id": result["id"]})
                else:
                    out.append({"type": request["entity_type"], "id": request.get("entity_id")})
            return out

        result = self.write_now(
            handle=handle,
            guard=guard,
            call="sg.batch",
            inputs={"requests": cleaned},
            planned=[
                Planned(
                    entity_type=", ".join(sorted({r["entity_type"] for r in cleaned})),
                    ids=[{"type": r["entity_type"], "id": r["entity_id"]} for r in cleaned if r.get("entity_id")],
                    new=cleaned,
                    call=lambda: sg.batch(cleaned),
                    result_ids=ids,
                )
            ],
            count=len(cleaned),
        )
        if result.reuse is not None:
            entities = list(result.reuse.entities)
            self.emit("entities", entities)
            self.emit("entity", entities[0] if entities else None)
            return "success", result.reuse.message("write again")
        entities = ids(result.results[0])
        self.emit("entities", entities)
        self.emit("entity", entities[0] if entities else None)
        return "success", (
            f"Executed {plural(len(cleaned), 'request')} in one transaction: {summary}. Change record: {result.record}."
        )

    def _check_scope(self, guard: Any, requests: list[dict[str, Any]]) -> None:
        """Creates: their data's project. Updates and deletes: one sg.find per entity type for the records' project.
        Types with no project field are site-wide and refused, except the session's own Project record."""
        guard.check_project()
        by_type: dict[str, list[int]] = {}
        for request in requests:
            entity_type = request["entity_type"]
            if request["request_type"] == "create":
                project = request["data"].get("project")
                guard.check_record(entity_type, None, project, has_project=self._has_project(entity_type))
            else:
                by_type.setdefault(entity_type, []).append(request["entity_id"])
        if not by_type:
            return
        sg = self.sg()
        for entity_type, ids in by_type.items():
            has_project = self._has_project(entity_type)
            rows = sg.find(entity_type, [["id", "in", sorted(set(ids))]], ["project"] if has_project else []) or []
            found = {row["id"]: row for row in rows}
            missing = sorted(set(ids) - set(found))
            if missing:
                msg = f"No {entity_type} {', '.join(map(str, missing))} (retired, or not visible). Nothing was sent."
                raise RuntimeError(msg)
            for row in rows:
                guard.check_record(entity_type, row["id"], row.get("project"), has_project=has_project)

    def _has_project(self, entity_type: str) -> bool:
        return has_project_field(self.cached_type(entity_type)[0], entity_type)
