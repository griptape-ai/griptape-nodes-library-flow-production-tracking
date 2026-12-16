"""Flow Create: `sg.create(entity_type, data, return_fields)`.

run:
- dry run (default): shows the calls, writes nothing, and outputs pending entities ("the Version this Create will
  make") so the nodes after it can dry-run too.
- execute: one `sg.create` per record, each atomic on its own, through the write guard and the change record.
- batch: outputs the calls as `sg.batch` create requests on `requests`, for Flow Batch, plus pending entities.

The session's project goes into `project` unless the data sets it (a different project is refused).
"""

from __future__ import annotations

from typing import Any

from flow_tracking import base, client, schema
from flow_tracking._kit.declare import data_field_specs, default_fields
from flow_tracking._kit.errors import WriteRefused
from flow_tracking._kit.models import FieldKind, ParamSpec
from flow_tracking._kit.pending import is_pending, make_pending, require_real
from flow_tracking._kit.run import RunMode
from flow_tracking.base import Planned
from flow_tracking.data_node import DataFieldsNode
from flow_tracking.find import NO_PROJECT_FIELD
from flow_tracking.labels import LABELS
from flow_tracking.values import call_text, is_entity, label, plural, short
from griptape_nodes.exe_types.core_types import Parameter, ParameterMode
from griptape_nodes.traits.multi_options import MultiOptions

OFFERED = (RunMode.DRY, RunMode.NOW, RunMode.DEFER)
IF_EXISTS = ("create", "reuse")


def preview_fields(item: dict[str, Any]) -> dict[str, Any]:
    """The values a pending record will have, for the nodes after it to show (a report of what a dry run would make).

    Scalars as they are, links as {type, id, name} (a pending link keeps only its type, name and pending key). Never
    used for a call: entity values are reduced to {type, id} before anything is sent.
    """
    out: dict[str, Any] = {}
    for code, value in item.items():
        if code in ("project", "type", "id", "pending"):
            continue
        if isinstance(value, str | int | float | bool) or value is None:
            out[code] = value
        elif is_pending(value):
            out[code] = {k: value[k] for k in ("type", "id", "pending", "name") if k in value}
        elif is_entity(value):
            out[code] = {k: value[k] for k in ("type", "id", "name") if k in value}
    return out


def has_project_field(spec: Any, entity_type: str) -> bool:
    """Whether records of this type sit in a project. Without one (people, groups, steps...) they're site-wide."""
    return ("project" in spec.fields) if spec is not None else entity_type not in NO_PROJECT_FIELD


def addressees(data: dict[str, Any]) -> list[str]:
    people = []
    for code in ("addressings_to", "addressings_cc"):
        for person in data.get(code) or []:
            people.append(label(person) if isinstance(person, dict) else str(person))
    return people


class FlowCreate(DataFieldsNode):
    """Create Flow Production Tracking records from data fields: one sg.create per record."""

    OPERATION = "create"
    DRIVING = ("entity_type", "fields")

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.add_type_and_load()
        self.add_parameter(
            Parameter(
                name="return_fields",
                type="list",
                input_types=["list", "str", "json", "any"],
                default_value=[],
                tooltip="Fields sg.create returns for each new record, besides type and id.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={MultiOptions(choices=["code"], placeholder="Select...", allow_user_created_options=True)},
            )
        )
        self.add_write_group(OFFERED)
        self.add_choice(
            "if_exists",
            IF_EXISTS,
            "create",
            "create: always make a new record. reuse: first look for a record with the same name in the project "
            "(and the same links, e.g. the same sg_sequence) and output it instead of making another. The lookup is "
            "one sg.find; the dry run says which records it reuses.",
            parent=base.WRITE_GROUP,
        )
        self.add_output("requests", "batch: the sg.batch create requests, for Flow Batch.", "list")
        self.add_output("entity", "The first of entities.", "json")
        self.add_output("entities", "The records made (execute), or pending ones (dry run, batch).", "list")
        self.finish_init()
        self.start_declaration()
        self.set_choices("entity_type", self.entity_type_choices())
        self.set_note("load_note", self.loaded_text())
        self._refresh_return_fields()

    def declare_fields(self, settings: dict[str, Any]) -> list[ParamSpec]:
        entity_type = schema.type_code(settings.get("entity_type"))
        return data_field_specs(self.spec(entity_type), settings.get("fields"), "create")

    def on_type_changed(self) -> None:
        if self.get_parameter_by_name("fields") is not None:
            picks = default_fields(self.spec(), "create") or [schema.guess_name_field(self.entity_type())]
            self.apply({"entity_type": self.get_parameter_value("entity_type"), "fields": picks})
            self.set_parameter_value("fields", picks)

    def refresh(self) -> None:
        super().refresh()
        self._refresh_return_fields()

    def _refresh_return_fields(self) -> None:
        spec = self.spec()
        self.set_choices("return_fields", sorted(spec.fields) if spec else ["code"], keep_current=False)

    # ---- running -------------------------------------------------------------------------------------------------

    def execute(self) -> tuple[str, str]:
        handle = self.require_handle()
        mode = self.run_mode(OFFERED)
        entity_type = self.entity_type()
        if not entity_type:
            raise RuntimeError("Pick an entity_type.")
        guard = self.guard(mode, handle)
        data, _ = self.raw_data()
        items = guard.expand(
            data,
            self.single_codes(data),
            one_per_item=bool(self.get_parameter_value("one_per_item")),
            noun=f"{entity_type}s",
        )
        items = [self.coerce_item(item) for item in items]
        spec = self.spec(entity_type)
        has_project = has_project_field(spec, entity_type)
        session_project = client.project_ref(client.project_of(handle))
        for item in items:
            if has_project and session_project and not item.get("project"):
                item["project"] = session_project
        self._reused: dict[int, dict[str, Any]] = {}
        self._total = len(items)
        if self.get_parameter_value("if_exists") == "reuse":
            self._reused = self._existing(entity_type, items, has_project)
            items = [item for i, item in enumerate(items) if i not in self._reused]
        if self._reused:
            names = ", ".join(label(e) for e in list(self._reused.values())[:3])
            more = ", ..." if len(self._reused) > 3 else ""
            reused_note = f"Reuses {plural(len(self._reused), 'existing ' + entity_type)}: {names}{more}."
        else:
            reused_note = ""
        return_fields = [str(f) for f in (self.get_parameter_value("return_fields") or [])]
        calls = [call_text("sg.create", entity_type, item, return_fields or None) for item in items]
        project_name = (client.project_of(handle) or {}).get("name") or "the session's project"
        notes = []
        try:
            for item in items:
                guard.check_record(entity_type, None, item.get("project"), has_project=has_project)
        except WriteRefused as e:
            if mode is not RunMode.DRY:
                raise
            notes.append(f"{LABELS.now} would be refused: {e}")
        people = sorted({p for item in items for p in addressees(item)}) if entity_type == "Note" else []
        if people:
            notes.append(f"Flow Production Tracking will email {', '.join(people)}.")
        if reused_note:
            notes.insert(0, reused_note)
        if mode is RunMode.NOW:
            return self._execute_now(handle, guard, entity_type, items, return_fields, calls, project_name, notes)
        pending = [
            make_pending(
                entity_type,
                self.name,
                i + 1,
                **preview_fields(item),
                **({"name": n} if (n := self.name_of(entity_type, item)) else {}),
            )
            for i, item in enumerate(items)
        ]
        self._emit_entities(pending)
        self.set_calls("\n".join(calls))
        limit = guard.limit_note(len(items), "creates")
        if limit:
            notes.append(limit)
        tail = (" " + " ".join(notes)) if notes else ""
        if mode is RunMode.DEFER:
            requests = [
                {
                    "request_type": "create",
                    "entity_type": entity_type,
                    "data": item,
                    "return_fields": return_fields or None,
                }
                for item in items
            ]
            self.emit("requests", requests)
            return "warning", (
                f"Batch: {plural(len(items), 'create request')} on {entity_type} for Flow Batch. Nothing written "
                f"here.{tail}"
            )
        self.emit("requests", [])
        return "warning", (
            f"Dry run: {plural(len(items), 'sg.create call')} on {entity_type} in {project_name}. Nothing written. "
            f"Outputs {plural(len(items), 'pending ' + entity_type)} for the nodes after it.{tail}"
        )

    def _execute_now(
        self,
        handle: dict[str, Any],
        guard: Any,
        entity_type: str,
        items: list[dict[str, Any]],
        return_fields: list[str],
        calls: list[str],
        project_name: str,
        notes: list[str],
    ) -> tuple[str, str]:
        for item in items:
            for code, value in item.items():
                require_real(value, input_name=code, labels=LABELS)
        if not items:
            self._emit_entities([])
            self.emit("requests", [])
            self.set_calls("")
            return "success", f"Nothing to create on {entity_type}. {' '.join(notes)}".strip()
        sg = self.sg()

        def make(item: dict[str, Any]) -> Planned:
            return Planned(
                entity_type=entity_type,
                new=item,
                call=lambda: sg.create(entity_type, item, return_fields or None),
                result_ids=lambda result: [{"type": entity_type, "id": result["id"]}],
            )

        result = self.write_now(
            handle=handle,
            guard=guard,
            call="sg.create",
            inputs={"entity_type": entity_type, "items": items, "return_fields": return_fields},
            planned=[make(item) for item in items],
            reuse_fields=list(dict.fromkeys([*(code for item in items for code in item), *return_fields])),
        )
        entities = [dict(r) for r in result.results]
        self._emit_entities(entities)
        self.emit("requests", [])
        self.set_calls("\n".join(calls))
        if result.reuse is not None:
            return "success", result.reuse.message("write again")
        made = ", ".join(short(e, 40) for e in entities[:5])
        tail = (" " + " ".join(n for n in notes if "email" in n or n.startswith("Reuses"))) if notes else ""
        return "success", (
            f"Executed {plural(len(entities), 'sg.create')} on {entity_type} in {project_name}: {made}. "
            f"Change record: {result.record}.{tail}"
        )

    # ---- if_exists = reuse ---------------------------------------------------------------------------------------

    def _existing(self, entity_type: str, items: list[dict[str, Any]], has_project: bool) -> dict[int, dict[str, Any]]:
        """{item index: the record already there}, from ONE sg.find on the items' names in the project.

        A record matches when its name is the item's name and every real entity the item links to (sg_sequence,
        entity...) is the same. Items that link to a pending entity are new by definition: their parent is.
        """
        spec = self.spec(entity_type)
        name_field = spec.name_field if spec else schema.guess_name_field(entity_type)
        wanted: dict[int, str] = {}
        links: dict[int, dict[str, Any]] = {}
        for i, item in enumerate(items):
            name = item.get(name_field)
            if not isinstance(name, str | int) or name == "" or any(is_pending(v) for v in item.values()):
                continue
            wanted[i] = str(name)
            links[i] = {
                code: value
                for code, value in item.items()
                if code != "project" and is_entity(value) and self._is_link(spec, code)
            }
        if not wanted:
            return {}
        filters: list[Any] = [[name_field, "in", sorted(set(wanted.values()))]]
        project = items[0].get("project") if has_project else None
        if project:
            filters.append(["project", "is", project])
        codes = sorted({code for found in links.values() for code in found})
        rows = self.sg().find(entity_type, filters, [name_field, *codes]) or []
        out: dict[int, dict[str, Any]] = {}
        for i, name in wanted.items():
            for row in rows:
                if str(row.get(name_field)) != name:
                    continue
                if all(_same(row.get(code), value) for code, value in links[i].items()):
                    out[i] = {"type": entity_type, "id": row["id"], "name": name}
                    break
        return out

    @staticmethod
    def _is_link(spec: Any, code: str) -> bool:
        if spec is None or code not in spec.fields:
            return True
        return spec.fields[code].kind is FieldKind.LINK

    def _emit_entities(self, made: list[dict[str, Any]]) -> None:
        """The records in input order: reused ones where they were found, made (or pending) ones in between."""
        reused = getattr(self, "_reused", {})
        made_iter = iter(made)
        total = getattr(self, "_total", len(made))
        entities = [reused[i] if i in reused else next(made_iter, None) for i in range(total)] if reused else made
        entities = [e for e in entities if e is not None]
        self.emit("entities", entities)
        self.emit("entity", entities[0] if entities else None)


def _same(have: Any, want: Any) -> bool:
    return (
        isinstance(have, dict)
        and isinstance(want, dict)
        and (have.get("type"), have.get("id")) == (want.get("type"), want.get("id"))
    )
