"""Flow Update: update (`sg.update`), retire (`sg.delete`) and revive (`sg.revive`).

Before any write, the node reads what it's about to change in ONE `sg.find` per run: the old values of the
picked fields, the records' project (for the write scope) and their names. The dry run shows old -> new, and what
`set` drops on a multi-entity field. execute writes the old values into the change record, and outputs them on
`old_values`, so Update·update can put them back.

batch is offered on update and retire, the calls `sg.batch` takes. revive offers dry run and execute.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flow_tracking import schema
from flow_tracking._kit.declare import data_field_specs
from flow_tracking._kit.errors import WriteRefused
from flow_tracking._kit.models import FieldKind, ParamSpec
from flow_tracking._kit.pending import is_pending, pending_node, require_real
from flow_tracking._kit.run import RunMode
from flow_tracking.base import Planned
from flow_tracking.create import has_project_field
from flow_tracking.data_node import DataFieldsNode
from flow_tracking.labels import LABELS
from flow_tracking.values import call_text, entity_ref, is_entity, label, plural, short, to_entity
from griptape_nodes.exe_types.core_types import Parameter, ParameterMode

MODES = ("update", "retire", "revive")
OFFERED = {
    "update": (RunMode.DRY, RunMode.NOW, RunMode.DEFER),
    "retire": (RunMode.DRY, RunMode.NOW, RunMode.DEFER),
    "revive": (RunMode.DRY, RunMode.NOW),
}
RECORD = "the record (entity)"
ORDERED = {("Playlist", "versions"): ("PlaylistVersionConnection", "playlist", "version", "sg_sort_order")}
CALLS = {"update": "sg.update", "retire": "sg.delete", "revive": "sg.revive"}


def _key(entity: Mapping[str, Any]) -> tuple[str, Any]:
    return (str(entity.get("type")), entity.get("id"))


def removed_links(old: Any, new: Any) -> list[Any]:
    new_keys = {_key(e) for e in new or [] if isinstance(e, Mapping)}
    return [e for e in old or [] if isinstance(e, Mapping) and _key(e) not in new_keys]


class FlowUpdate(DataFieldsNode):
    """Change, retire or revive Flow Production Tracking records."""

    OPERATION = "update"
    DRIVING = ("mode", "entity_type", "fields")

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.add_choice(
            "mode", MODES, "update", "update: sg.update. retire: sg.delete (to the trash). revive: sg.revive."
        )
        self.add_parameter(
            Parameter(
                name="entity",
                type="json",
                input_types=["json", "dict", "list", "str", "any"],
                default_value=None,
                tooltip="The record to change: an entity from Find or Create, or Type:id. A list needs one per item. "
                "As an output: the first record changed.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY, ParameterMode.OUTPUT},
                ui_options={"placeholder_text": "wire an entity, or type Shot:1162"},
            )
        )
        self.add_type_and_load()
        self.add_write_group(OFFERED["update"])
        self.add_output("requests", "batch: the sg.batch requests, for Flow Batch.", "list")
        self.add_output("entities", "The records changed.", "list")
        self.add_output(
            "old_values", "The values before the update, per record: wire into Update to put them back.", "list"
        )
        self.finish_init()
        self.start_declaration()
        self.set_choices("entity_type", self.entity_type_choices())
        self.set_note("load_note", self.loaded_text())
        self.set_run_choices(OFFERED[self._mode()])

    def _mode(self) -> str:
        mode = str(self.get_parameter_value("mode") or "update")
        return mode if mode in MODES else "update"

    def declare_fields(self, settings: dict[str, Any]) -> list[ParamSpec]:
        if (settings.get("mode") or "update") != "update":
            return []
        entity_type = schema.type_code(settings.get("entity_type"))
        return data_field_specs(self.spec(entity_type), settings.get("fields"), "update")

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if not self._building and parameter.name == "mode":
            self.set_run_choices(OFFERED[self._mode()])

    # ---- running -------------------------------------------------------------------------------------------------

    def _entities(self, value: Any) -> list[Any]:
        if isinstance(value, str) and value.strip().startswith("["):
            value = to_entity(value)
        items = value if isinstance(value, list) else [value]
        return [to_entity(v, [self.entity_type()] if self.entity_type() else []) for v in items if v not in (None, "")]

    def execute(self) -> tuple[str, str]:
        handle = self.require_handle()
        mode = self._mode()
        run = self.run_mode(OFFERED[mode])
        guard = self.guard(run, handle)
        data, modes = self.raw_data() if mode == "update" else ({}, {})
        entities = self._entities(self.get_parameter_value("entity"))
        if not entities:
            raise RuntimeError("Wire the record to change into entity, or type Type:id.")
        for entity in entities:
            if not (is_entity(entity) or is_pending(entity)):
                raise RuntimeError(
                    f"entity must be a Flow Production Tracking entity (type and id) or Type:id, got {short(entity)}."
                )
        items = guard.expand(
            {RECORD: entities, **data},
            [RECORD, *self.single_codes(data)],
            one_per_item=bool(self.get_parameter_value("one_per_item")),
            noun="records",
        )
        items = [{"entity": item.pop(RECORD), "data": self.coerce_item(item)} for item in items]
        types = {str(item["entity"]["type"]) for item in items}
        entity_type = self.entity_type() or next(iter(types))
        if types != {entity_type}:
            raise RuntimeError(
                f"entity is {', '.join(sorted(types))} but entity_type is {entity_type}. Set entity_type to match, "
                "or split the records across Update nodes."
            )
        if mode == "update" and not data:
            raise RuntimeError("Pick at least one field under fields, and give it a value.")
        old = self._read_old(entity_type, items, mode, list(data))
        notes = self._check_scope(run, guard, items, old)
        calls, lines = self._preview(entity_type, items, old, modes, mode)
        if run is RunMode.NOW:
            return self._execute_now(handle, guard, entity_type, items, old, modes, mode, calls, lines)
        self.set_calls("\n".join(calls + lines))
        self.emit("entities", [item["entity"] for item in items])
        self.emit("entity", items[0]["entity"])
        self.emit("old_values", [old.get(item["entity"].get("id")) for item in items])
        ordered = self._order_writes(entity_type, items) if mode == "update" else 0
        limit = guard.limit_note(len(items) + ordered, "writes" if ordered else f"{CALLS[mode]} calls")
        tail = " ".join([*lines[:3], *notes, *([limit] if limit else [])])
        tail = f" {tail}" if tail else ""
        what = {"update": "update", "retire": "retire", "revive": "revive"}[mode]
        if run is RunMode.DEFER:
            requests = self._requests(entity_type, items, modes, mode)
            self.emit("requests", requests)
            return (
                "warning",
                f"Batch: {plural(len(items), what + ' request')} on {entity_type} for Flow Batch.{tail}",
            )
        self.emit("requests", [])
        after = self._after_pending(items)
        if mode == "retire":
            head = (
                f"Dry run{after}: retire {plural(len(items), entity_type)}. They can be revived from the site's trash."
            )
        elif mode == "revive":
            head = f"Dry run{after}: revive {plural(len(items), entity_type)} from the trash."
        else:
            names = ", ".join(label(item["entity"]) for item in items[:3])
            head = f"Dry run{after}: {plural(len(items), 'update')} on {names}{', ...' if len(items) > 3 else ''}."
        return "warning", head + tail

    @staticmethod
    def _after_pending(items: list[dict[str, Any]]) -> str:
        nodes = sorted({pending_node(item["entity"]) or "" for item in items if is_pending(item["entity"])} - {""})
        return f", after {', '.join(nodes)}" if nodes else ""

    def _read_old(
        self, entity_type: str, items: list[dict[str, Any]], mode: str, codes: list[str]
    ) -> dict[Any, dict[str, Any]]:
        """ONE sg.find for every record this node touches: old values, project and name."""
        ids = sorted({item["entity"]["id"] for item in items if not is_pending(item["entity"])})
        if not ids:
            return {}
        spec = self.spec(entity_type)
        name_field = spec.name_field if spec else schema.name_field(entity_type, ["code"])
        fields = list(
            dict.fromkeys([*codes, name_field, *(["project"] if has_project_field(spec, entity_type) else [])])
        )
        rows = self.sg().find(entity_type, [["id", "in", ids]], fields, retired_only=(mode == "revive")) or []
        found = {row["id"]: row for row in rows}
        missing = [i for i in ids if i not in found]
        if missing:
            where = "in the trash" if mode == "revive" else "(retired, or not visible to this script)"
            raise RuntimeError(f"No {entity_type} {', '.join(map(str, missing))} {where}. Nothing was written.")
        for item in items:
            row = found.get(item["entity"].get("id"))
            if row and not item["entity"].get("name") and row.get(name_field):
                item["entity"]["name"] = row[name_field]
        return found

    def _check_scope(self, run: RunMode, guard: Any, items: list[dict[str, Any]], old: dict[Any, Any]) -> list[str]:
        try:
            guard.check_project()
            for item in items:
                entity = item["entity"]
                row = old.get(entity.get("id")) or {}
                guard.check_record(
                    str(entity["type"]), entity.get("id"), row.get("project"), has_project=self._has_project(entity)
                )
        except WriteRefused as e:
            if run is not RunMode.DRY:
                raise
            return [f"{LABELS.now} would be refused: {e}"]
        return []

    def _has_project(self, entity: Mapping[str, Any]) -> bool:
        entity_type = str(entity["type"])
        return has_project_field(self.spec(entity_type), entity_type)

    def _preview(
        self, entity_type: str, items: list[dict[str, Any]], old: dict[Any, Any], modes: dict[str, str], mode: str
    ) -> tuple[list[str], list[str]]:
        calls, lines = [], []
        specs = self.value_specs()
        for item in items:
            entity = item["entity"]
            entity_id = entity["id"] if not is_pending(entity) else f"<id from {pending_node(entity)}>"
            if mode != "update":
                calls.append(call_text(CALLS[mode], entity_type, entity_id))
                continue
            calls.append(
                call_text("sg.update", entity_type, entity_id, item["data"], multi_entity_update_modes=modes or None)
            )
            row = old.get(entity.get("id")) or {}
            changes = []
            for code, value in item["data"].items():
                was = row.get(code)
                spec = specs.get(code)
                if spec is not None and spec.kind is FieldKind.MULTILINK and modes.get(code, "add") == "set":
                    gone = removed_links(was, value)
                    if gone:
                        names = ", ".join(label(e) for e in gone[:3])
                        changes.append(
                            f"set on {code} removes {plural(len(gone), 'link')} ({names}) and adds {len(value or [])}"
                        )
                        continue
                if row:
                    changes.append(f"{code} {short(was, 40)} -> {short(value, 40)}")
            if changes:
                lines.append(f"{label(entity)}: {'; '.join(changes)}.")
            for code, value in item["data"].items():
                if (entity_type, code) in ORDERED and value:
                    names = ", ".join(label(v) for v in value[:3]) + (", ..." if len(value) > 3 else "")
                    lines.append(
                        f"Then sets sg_sort_order on the {plural(len(value), 'PlaylistVersionConnection')} so "
                        f"{label(entity)} plays in this order: {names}."
                    )
        return calls, lines

    @staticmethod
    def _order_writes(entity_type: str, items: list[dict[str, Any]]) -> int:
        """How many sort-order writes `_order_calls` adds: one per wired record in an ordered field."""
        return sum(
            len([v for v in value if is_entity(v)])
            for item in items
            for code, value in item["data"].items()
            if ORDERED.get((entity_type, code)) and value
        )

    def _order_calls(
        self, sg: Any, entity_type: str, items: list[dict[str, Any]], modes: dict[str, str]
    ) -> list[tuple[Planned, int]]:
        """For fields whose order lives on a connection entity (Playlist versions): one sg.batch per record, run after
        its update, setting the sort order to the order the versions were wired in. Returns (call, writes) pairs."""
        out = []
        for item in items:
            for code, value in item["data"].items():
                order = ORDERED.get((entity_type, code))
                if not order or not value:
                    continue
                conn_type, parent_field, child_field, sort_field = order
                parent = entity_ref(item["entity"])
                wanted = [(v["type"], v["id"]) for v in value if is_entity(v)]
                append = modes.get(code) == "add"  # sg.update's own default is set

                def call(
                    parent: dict[str, Any] = parent,
                    wanted: list[tuple[str, Any]] = wanted,
                    append: bool = append,
                    order: tuple[str, str, str, str] = order,
                ) -> Any:
                    conn_type, parent_field, child_field, sort_field = order
                    rows = sg.find(conn_type, [[parent_field, "is", parent]], [child_field, sort_field]) or []
                    by_child = {(r[child_field]["type"], r[child_field]["id"]): r for r in rows if r.get(child_field)}
                    others = [r for key, r in by_child.items() if key not in wanted]
                    start = 0
                    if append:
                        start = max([r.get(sort_field) or 0 for r in others] + [len(others)])
                    requests = [
                        {
                            "request_type": "update",
                            "entity_type": conn_type,
                            "entity_id": by_child[key]["id"],
                            "data": {sort_field: start + n},
                        }
                        for n, key in enumerate(wanted, 1)
                        if key in by_child
                    ]
                    return sg.batch(requests) if requests else []

                plan = Planned(
                    entity_type=conn_type,
                    ids=[parent],
                    new={sort_field: [{"type": t, "id": i} for t, i in wanted]},
                    call=call,
                    weight=len(wanted),
                )
                out.append((plan, len(wanted)))
        return out

    def _requests(
        self, entity_type: str, items: list[dict[str, Any]], modes: dict[str, str], mode: str
    ) -> list[dict[str, Any]]:
        out = []
        for item in items:
            entity = item["entity"]
            request: dict[str, Any] = {
                "request_type": "update" if mode == "update" else "delete",
                "entity_type": entity_type,
                "entity_id": entity.get("id"),
            }
            if mode == "update":
                request["data"] = item["data"]
                if modes:
                    request["multi_entity_update_modes"] = dict(modes)
            if is_pending(entity):
                request["entity"] = dict(entity)
            out.append(request)
        return out

    def _execute_now(
        self,
        handle: dict[str, Any],
        guard: Any,
        entity_type: str,
        items: list[dict[str, Any]],
        old: dict[Any, Any],
        modes: dict[str, str],
        mode: str,
        calls: list[str],
        lines: list[str],
    ) -> tuple[str, str]:
        for item in items:
            require_real(item["entity"], input_name="entity", labels=LABELS)
            for code, value in item["data"].items():
                require_real(value, input_name=code, labels=LABELS)
        sg = self.sg()

        def make(item: dict[str, Any]) -> Planned:
            entity = item["entity"]
            entity_id = entity["id"]
            row = old.get(entity_id) or {}
            if mode == "update":
                was = {code: row.get(code) for code in item["data"]}

                def call() -> Any:
                    return sg.update(entity_type, entity_id, item["data"], multi_entity_update_modes=modes or None)

                return Planned(entity_type=entity_type, ids=[entity_ref(entity)], old=was, new=item["data"], call=call)
            method = sg.delete if mode == "retire" else sg.revive
            return Planned(
                entity_type=entity_type,
                ids=[entity_ref(entity)],
                old={"project": row.get("project")} if row else None,
                call=lambda: method(entity_type, entity_id),
            )

        planned = [make(item) for item in items]
        ordering = self._order_calls(sg, entity_type, items, modes) if mode == "update" else []
        result = self.write_now(
            handle=handle,
            guard=guard,
            call=CALLS[mode],
            inputs={
                "mode": mode,
                "entity_type": entity_type,
                "items": [{"entity": entity_ref(i["entity"]), "data": i["data"]} for i in items],
                "modes": modes,
            },
            planned=planned + [plan for plan, _ in ordering],
            count=len(planned) + sum(n for _, n in ordering) if ordering else None,
        )
        entities = [item["entity"] for item in items]
        self.emit("entities", entities)
        self.emit("entity", entities[0])
        self.emit("old_values", [old.get(e["id"]) for e in entities])
        self.emit("requests", [])
        self.set_calls("\n".join(calls + lines))
        if result.reuse is not None:
            return "success", result.reuse.message("write again")
        if mode == "update":
            verb = f"Executed {plural(len(items), 'sg.update')} on {entity_type}"
        elif mode == "retire":
            verb = f"Retired {plural(len(items), entity_type)} (revive brings them back)"
        else:
            verb = f"Revived {plural(len(items), entity_type)}"
        detail = f" {' '.join(lines[:3])}" if lines else ""
        return "success", f"{verb}.{detail} Change record: {result.record}."
