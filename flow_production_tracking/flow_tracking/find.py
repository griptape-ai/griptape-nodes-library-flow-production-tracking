"""Flow Find: `sg.find` (or `sg.find_one` with "first only"), and `sg.schema_field_read` in schema mode.

filters is one parameter drawn by the FilterBuilder widget. Its value is the list `sg.find` takes,
`[[field, operator, value], ...]`, typed or wired. Either way it's checked in Python against the type's fields and the
Flow Production Tracking operator table (`schema.OPERATORS`) before the call.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from flow_tracking import client, schema
from flow_tracking._kit.filters import validate_shotgrid, widget_ui_options
from flow_tracking._kit.models import EntityTypeSpec
from flow_tracking._kit.pending import require_real
from flow_tracking.base import LIBRARY, ChoiceList, FlowNode
from flow_tracking.labels import LABELS
from flow_tracking.match import (
    DEFAULT_LATEST_ORDER,
    JOINS,
    MATCH_OPERATORS,
    ONE_PER,
    attach,
    match_filter,
    match_items,
    pending_items,
)
from flow_tracking.values import call_text, plural
from griptape_nodes.exe_types.core_types import Parameter, ParameterGroup, ParameterMode
from griptape_nodes.exe_types.param_types.parameter_bool import ParameterBool
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.traits.multi_options import MultiOptions
from griptape_nodes.traits.widget import Widget

MODES = ("find", "schema")
FIND_ONLY = (
    "filters",
    "filter_operator",
    "project_only",
    "match",
    "match_field",
    "match_operator",
    "match_2",
    "match_field_2",
    "match_operator_2",
    "fields",
    "order",
    "one_per",
    "limit",
    "offset",
    "first_only",
    "fail_if_empty",
    "retired_only",
)
MORE_MATCHING = "More matching"
SCHEMA_ONLY = ("field",)
FIND_OUTPUTS = ("entities", "entity", "count", "matched")
SCHEMA_OUTPUTS = ("schema", "field_list")
LOAD_NOTE = "load_note"
DIRECTIONS = ("asc", "desc")
NO_PROJECT_FIELD = frozenset({"Project", "HumanUser", "ApiUser", "Group", "Department", "Step", "PermissionRuleSet"})
SERVER_PAGE_SIZE = 500  # shotgun_api3's default when the server doesn't send api_max_entities_per_page


def records_per_page(sg: Any) -> int:
    """The most records one sg.find page holds: the server's api_max_entities_per_page, else 500."""
    size = getattr(getattr(sg, "config", None), "records_per_page", None)
    return size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else SERVER_PAGE_SIZE


def default_fields(spec: EntityTypeSpec | None, entity_type: str = "") -> list[str]:
    if spec is None:
        return [schema.guess_name_field(entity_type)]
    wanted = [spec.name_field, "sg_status_list", "description", "entity", "project"]
    return [c for c in dict.fromkeys(wanted) if c in spec.fields]


def plain_values(value: Any) -> Any:
    """Flow Production Tracking's datetime values as ISO 8601 text (UTC), so records save with a workflow and pass through any node
    (Execute Python, JSON, CSV). Dates already come back as "YYYY-MM-DD" text."""
    if isinstance(value, datetime):
        return (value.astimezone(UTC) if value.tzinfo else value).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: plain_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain_values(v) for v in value]
    return value


def field_table(entity_type: str, raw: dict[str, Any]) -> str:
    """schema_field_read as a short text table for a prompt: one line per visible field."""
    lines = [f"{entity_type} fields (code | data type | label | values or links):"]
    for code, info in sorted(raw.items()):
        if not isinstance(info, dict):
            continue
        spec = schema.field_spec(code, info)
        if (info.get("visible") or {}).get("value") is False:
            continue
        extra = ", ".join(c.value for c in spec.choices[:20]) or ", ".join(spec.link_types)
        lines.append(f"{code} | {spec.native_type} | {spec.label}{f' | {extra}' if extra else ''}")
    return "\n".join(lines)


def parse_order(rows: Any) -> list[dict[str, str]]:
    """Order rows ("created_at desc", or just "code") as sg.find's order list."""
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("field_name"):
            out.append({"field_name": str(row["field_name"]), "direction": str(row.get("direction") or "asc")})
            continue
        parts = str(row or "").split()
        if not parts:
            continue
        direction = parts[1].lower() if len(parts) > 1 and parts[1].lower() in DIRECTIONS else "asc"
        out.append({"field_name": parts[0], "direction": direction})
    return out


class FlowFind(FlowNode):
    """Find Flow Production Tracking records of one entity type with sg.find filters, or read a type's schema."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.add_choice(
            "mode", MODES, "find", "find: sg.find (sg.find_one with first only). schema: sg.schema_field_read."
        )
        self.add_entity_type()
        self.add_button(
            "load_from_flow",
            "Load from Flow",
            "Read this type's fields, data types, list values and link targets (schema_field_read). Cached per site, "
            "project and type, so nodes on the same type share one load.",
            lambda button, details: self.on_button(self.load),  # noqa: ARG005
        )
        self.add_note(LOAD_NOTE)
        self.add_choice("field", [""], "", "schema mode: one field code, or empty for every field.", custom=True)
        self.add_parameter(
            Parameter(
                name="filters",
                type="list",
                input_types=["list", "json", "str", "any"],
                default_value=[],
                tooltip="sg.find filters: [[field, operator, value], ...]. Typed rows or a wired list; checked before "
                "the call.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={Widget(name="FilterBuilder", library=LIBRARY)},
                ui_options=widget_ui_options(None, schema.OPERATORS, "shotgrid"),
            )
        )
        self.add_choice("filter_operator", ("all", "any"), "all", "all: every filter must match. any: one is enough.")
        self.add_parameter(
            ParameterBool(
                name="project_only",
                default_value=True,
                tooltip='Add ["project", "is", <session project>] to the filters, for types that have a project.',
                allow_output=False,
                display_name="project only",
            )
        )
        self._add_match("")
        self.add_node_element(
            ParameterGroup(name=MORE_MATCHING, collapsed=True, ui_options={"display_name": MORE_MATCHING})
        )
        self._add_match("_2", parent=MORE_MATCHING)
        self.add_parameter(
            Parameter(
                name="fields",
                type="list",
                input_types=["list", "str", "json", "any"],
                default_value=["code"],
                tooltip="Fields to return, as field codes. Dot paths (sg_sequence.Sequence.code) work too.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={MultiOptions(choices=["code"], placeholder="Select...", allow_user_created_options=True)},
            )
        )
        self.add_parameter(
            ChoiceList(
                name="order",
                input_types=["str"],
                type="str",
                default_value=[],
                tooltip="Order rows: a field code and asc or desc, e.g. created_at desc.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
            )
        )
        self.add_choice(
            "one_per",
            ONE_PER,
            "all",
            "all: every record found. latest: only the first record per matched value, in this Find's order "
            "(newest created first unless order is set), e.g. the latest Version per Task.",
        )
        self.add_parameter(
            ParameterInt(name="limit", default_value=0, tooltip="Most records to return. 0: all.", allow_output=False)
        )
        self.add_parameter(
            ParameterInt(
                name="offset",
                default_value=0,
                tooltip="Skip this many records first, for paging (sg.find's page when it lines up with limit).",
                allow_output=False,
            )
        )
        self.add_parameter(
            ParameterBool(
                name="first_only",
                default_value=False,
                tooltip="sg.find_one: the first match only.",
                allow_output=False,
                display_name="first only",
            )
        )
        self.add_parameter(
            ParameterBool(
                name="fail_if_empty",
                default_value=False,
                tooltip="Stop the run when nothing is found, so the nodes after this one never write against "
                "nothing (a Version with no shot). Off: an empty result is a warning.",
                allow_output=False,
                display_name="fail if empty",
            )
        )
        self.add_parameter(
            ParameterBool(name="retired_only", default_value=False, tooltip="Only retired records.", allow_output=False)
        )
        self.add_output("entities", "Every record found: dicts with type, id and the fields asked for.", "list")
        self.add_output("entity", "The first record found.", "json")
        self.add_output("count", "How many records were found.", "int")
        self.add_output(
            "matched",
            "With match_field on is or in: each record wired into match, with what was found for it attached "
            "under the entity type (task['Version']) and a count (task['Version_count']).",
            "list",
        )
        self.add_output("schema", "schema mode: what schema_field_read returned.", "json")
        self.add_output(
            "field_list",
            "schema mode: the type's fields as a short text table (code, data type, label, values or links), sized "
            "for an agent's prompt.",
            "str",
        )
        self.finish_init()
        self._apply_mode()
        self._refresh_type(push=False)

    def _add_match(self, suffix: str, parent: str | None = None) -> None:
        """match, match_field, match_operator: one filter whose value comes in on a wire."""
        second = " A second wired filter, joined to the first with AND." if suffix else ""
        match = Parameter(
            name=f"match{suffix}",
            type="any",
            input_types=["any"],
            default_value=None,
            tooltip=f"The value(s) for match_field{suffix}: entities from another Find or Create, or text (comma or "
            f"new line separated for in). Adds [field, operator, values] to the filters.{second}",
            allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
        )
        if parent:
            match.parent_element_name = parent
        self.add_parameter(match)
        self.add_choice(
            f"match_field{suffix}",
            [""],
            "",
            "The field match is compared with, e.g. sg_task to find the Versions of the Tasks wired into match. "
            "Empty: off.",
            custom=True,
            parent=parent,
        )
        self.add_choice(
            f"match_operator{suffix}",
            MATCH_OPERATORS,
            "in",
            f"How match_field{suffix} is compared with match{suffix}. in: any of them (a list). is: exactly one value.",
            custom=True,
            parent=parent,
        )

    # ---- edit time -----------------------------------------------------------------------------------------------

    def _apply_mode(self) -> None:
        schema_mode = self.get_parameter_value("mode") == "schema"
        for name in FIND_ONLY:
            (self.hide_parameter_by_name if schema_mode else self.show_parameter_by_name)(name)
        for name in SCHEMA_ONLY:
            (self.show_parameter_by_name if schema_mode else self.hide_parameter_by_name)(name)
        for name in FIND_OUTPUTS:
            (self.hide_parameter_by_name if schema_mode else self.show_parameter_by_name)(name)
        for name in SCHEMA_OUTPUTS:
            (self.show_parameter_by_name if schema_mode else self.hide_parameter_by_name)(name)
        group = self.get_group_by_name_or_element_id(MORE_MATCHING)
        if group is not None:
            group.update_ui_options_key("hide", schema_mode)

    def _refresh_type(self, *, push: bool = True) -> None:
        """Fill the dropdowns and the widget from the cache for this type. Never calls Flow Production Tracking."""
        self.set_choices("entity_type", self.entity_type_choices())
        spec, _ = self.cached_type()
        codes = sorted(spec.fields) if spec else []
        defaults = default_fields(spec, self.entity_type())
        self.set_choices("fields", codes or defaults, keep_current=False)
        current = self.get_parameter_value("fields")
        if push and (not current or (len(current) == 1 and current[0] in schema.NAME_CANDIDATES)):
            # Still on a type's default: follow the type (Task has content, not code).
            self.set_parameter_value("fields", defaults)
        self.set_choices("field", ["", *codes])
        self.set_choices("match_field", ["", *codes])
        self.set_choices("match_field_2", ["", *codes])
        self.set_choices("order", [f"{c} {d}" for c in codes for d in DIRECTIONS])
        self.set_note(LOAD_NOTE, self.loaded_text())
        self._push_filters(spec, push=push)

    def _push_filters(self, spec: EntityTypeSpec | None, *, push: bool = True) -> None:
        """New fields for the FilterBuilder, then resend the value so the editor calls the widget's update()."""
        parameter = self.get_parameter_by_name("filters")
        options = widget_ui_options(
            spec.fields if spec else None,
            schema.OPERATORS,
            "shotgrid",
            loaded=self.loaded_text() if spec else "",
            wired="filters" in self._wired,
        )
        parameter.update_ui_options(options)
        if push:
            current = self.get_parameter_value("filters")
            self.set_parameter_value("filters", list(current) if isinstance(current, list) else current)

    def load(self) -> str:
        spec = self.load_type()
        self._refresh_type()
        return f"Loaded {self.entity_type()}: {plural(len(spec.fields), 'field')}."

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if self._building:
            return
        if parameter.name == "mode":
            self._apply_mode()
        elif parameter.name in ("entity_type", "sg"):
            self._refresh_type()

    def wires_changed(self, name: str, *, wired: bool) -> None:
        if name == "filters":
            self.get_parameter_by_name("filters").update_ui_options({"wired": wired})

    # ---- running -------------------------------------------------------------------------------------------------

    def execute(self) -> tuple[str, str]:
        handle = self.require_handle()
        entity_type = self.entity_type()
        if not entity_type:
            raise RuntimeError("Pick an entity_type.")
        if self.get_parameter_value("mode") == "schema":
            return self._schema(handle, entity_type)
        return self._find(handle, entity_type)

    def _find(self, handle: dict[str, Any], entity_type: str) -> tuple[str, str]:
        spec, _ = self.cached_type(entity_type)
        raw = self.get_parameter_value("filters")
        require_real(raw, input_name="filters", labels=LABELS)
        filters = validate_shotgrid(raw, spec.fields if spec else None, schema.OPERATORS)
        filter_operator = self.get_parameter_value("filter_operator") or "all"
        if filter_operator == "any" and filters:
            # "any" is for the typed filters only: the project and match filters always apply.
            filters = [{"filter_operator": "any", "filters": filters}]
        project = client.project_ref(client.project_of(handle))
        has_project = ("project" in spec.fields) if spec else entity_type not in NO_PROJECT_FIELD
        if self.get_parameter_value("project_only") and project and has_project:
            filters = [*filters, ["project", "is", project]]
        fields = self.get_parameter_value("fields") or default_fields(spec, entity_type)
        if isinstance(fields, str):
            fields = [f.strip() for f in fields.split(",") if f.strip()]
        fields = list(fields)
        order = parse_order(self.get_parameter_value("order"))
        matches = [m for m in (self._match(spec, ""), self._match(spec, "_2")) if m is not None]
        match = matches[0] if matches else None
        for field, operator, items in matches:
            if not items:
                if operator in ("not_in", "is_not"):
                    continue  # an empty exclusion list excludes nothing
                return self._no_match(field)
            if spec is not None and field in spec.fields:
                date_time = spec.fields[field].native_type == "date_time"
            else:
                date_time = field.rsplit(".", 1)[-1].endswith("_at")
            filters = [*filters, match_filter(field, operator, items, date_time=date_time)]
            if field not in fields:
                fields.append(field)
        per_match = self._per_match(match)
        if matches:
            filters = validate_shotgrid(filters, spec.fields if spec else None, schema.OPERATORS)
            if per_match == "latest" and not order:
                order = list(DEFAULT_LATEST_ORDER)
        filter_operator = "all"
        retired = bool(self.get_parameter_value("retired_only"))
        limit = int(self.get_parameter_value("limit") or 0)
        sg = self.sg()
        kwargs: dict[str, Any] = {"order": order or None, "filter_operator": filter_operator, "retired_only": retired}
        if self.get_parameter_value("first_only"):
            text = call_text("sg.find_one", entity_type, filters, fields, **kwargs)
            row = sg.find_one(entity_type, filters, list(fields), **kwargs)
            rows = [row] if row else []
        else:
            offset = max(int(self.get_parameter_value("offset") or 0), 0)
            if offset and limit and offset % limit == 0 and limit <= records_per_page(sg):
                # sg.find pages by limit (only up to the server's page size, else it pages by that size and
                # `page` counts those pages): an offset that lines up is one page further on.
                page = offset // limit + 1
                text = call_text("sg.find", entity_type, filters, fields, limit=limit, page=page, **kwargs)
                rows = sg.find(entity_type, filters, list(fields), limit=limit, page=page, **kwargs) or []
            else:
                fetch = limit + offset if limit else 0
                text = call_text("sg.find", entity_type, filters, fields, limit=fetch or None, **kwargs)
                rows = (sg.find(entity_type, filters, list(fields), limit=fetch, **kwargs) or [])[offset:]
                if offset:
                    text += f"  # then skips the first {offset}"
        rows = [plain_values(row) for row in rows]
        if not rows and self.get_parameter_value("fail_if_empty"):
            self.set_calls(text)
            raise RuntimeError(f"No {entity_type} matched, and fail if empty is on: stopping here.")
        joined = ""
        matched: list[Any] = []
        if match is not None and match[1] in JOINS:
            field, _, items = match
            matched, rows = attach(items, rows, field, entity_type, per_match)
            hits = sum(1 for m in matched if m.get(f"{entity_type}_count"))
            latest = " (latest each)" if per_match == "latest" else ""
            joined = f" {hits} of {len(items)} matched values have one{latest}."
        self.set_calls(text)
        self.emit("entities", rows)
        self.emit("entity", rows[0] if rows else None)
        self.emit("count", len(rows))
        self.emit("matched", matched)
        unchecked = "" if spec else f" {entity_type} fields not loaded: filters not checked against the schema."
        return "success", f"{plural(len(rows), entity_type + ' record')}.{joined}{unchecked}"

    def _match(self, spec: EntityTypeSpec | None, suffix: str) -> tuple[str, str, list[Any]] | None:
        """(field, operator, items) when match_field{suffix} is set, else None."""
        field = str(self.get_parameter_value(f"match_field{suffix}") or "").strip()
        if not field:
            return None
        operator = str(self.get_parameter_value(f"match_operator{suffix}") or "in").strip()
        items = match_items(self.get_parameter_value(f"match{suffix}"))
        waiting = pending_items(items)
        if waiting:
            require_real(waiting[0], input_name=f"match{suffix}", labels=LABELS)
        if spec is not None and field not in spec.fields and "." not in field:
            raise RuntimeError(f"match_field{suffix} {field} isn't a {spec.code} field.")
        return field, operator, items

    def _per_match(self, match: tuple[str, str, list[Any]] | None) -> str:
        per_match = str(self.get_parameter_value("one_per") or "all")
        if per_match not in ONE_PER:
            raise RuntimeError(f"one_per must be one of {', '.join(ONE_PER)}, got {per_match!r}.")
        if per_match == "latest" and (match is None or match[1] not in JOINS):
            raise RuntimeError("one_per latest needs match_field with match_operator in or is.")
        return per_match

    def _no_match(self, field: str) -> tuple[str, str]:
        if self.get_parameter_value("fail_if_empty"):
            raise RuntimeError(f"match is empty, so nothing can match {field}, and fail if empty is on.")
        self.set_calls("")
        self.emit("entities", [])
        self.emit("entity", None)
        self.emit("count", 0)
        self.emit("matched", [])
        return "warning", f"match is empty, so nothing can match {field}. No call made."

    def _schema(self, handle: dict[str, Any], entity_type: str) -> tuple[str, str]:
        field = str(self.get_parameter_value("field") or "").strip()
        project = client.project_of(handle)
        sg = self.sg()
        text = call_text("sg.schema_field_read", entity_type, field or None, project_entity=client.project_ref(project))
        if field:
            result = sg.schema_field_read(entity_type, field, project_entity=client.project_ref(project)) or {}
            raw = result.get(field) or {}
            spec = schema.field_spec(field, raw) if raw else None
            summary = (
                f"{field} on {entity_type}: {spec.native_type}"
                + (f", {plural(len(spec.choices), 'value')}" if spec and spec.choices else "")
                + (f", links to {', '.join(spec.link_types)}" if spec and spec.link_types else "")
                + "."
                if spec
                else f"{entity_type} has no field {field}."
            )
        else:
            result = sg.schema_field_read(entity_type, project_entity=client.project_ref(project)) or {}
            loaded = schema.load_fields_from(result, handle["site"], project, entity_type)
            self._refresh_type()
            summary = f"{entity_type}: {plural(len(loaded.fields), 'field')}."
        self.set_calls(text)
        self.emit("schema", result)
        self.emit("field_list", field_table(entity_type, result))
        return "success", summary
