"""Create and Update share this: an entity type, a "Load from Flow" button, and data fields.

Data fields come from the kit (`data_field_specs`): a `fields` multi-select, and one parameter per picked field under
"values", named by its field code, with an input for its kind. Update also gets `<code>__mode` (add, remove, set) for
multi-entity fields. Changing the type or the picks rebuilds the values with the kit's declaration rules: wires and
typed values survive where the new shape can hold them.
"""

from __future__ import annotations

from typing import Any

from flow_tracking import schema
from flow_tracking._kit.declare import VALUES_GROUP, Declaration, data_values
from flow_tracking._kit.models import LIST_KINDS, EntityTypeSpec, ParamSpec
from flow_tracking.base import FlowNode
from flow_tracking.values import coerce, parse_json_text, plural
from griptape_nodes.exe_types.core_types import Parameter

LOAD_NOTE = "load_note"
VALUE_SUFFIX = "__value"


class DataFieldsNode(FlowNode):
    OPERATION = "create"
    DRIVING: tuple[str, ...] = ("entity_type", "fields")

    def add_type_and_load(self) -> None:
        self.add_entity_type()
        self.add_button(
            "load_from_flow",
            "Load from Flow",
            "Read this type's fields, data types, list values, link targets and mandatory fields "
            "(schema_field_read). Cached per site, project and type.",
            lambda button, details: self.on_button(self.load),  # noqa: ARG005
        )
        self.add_note(LOAD_NOTE)

    def start_declaration(self) -> None:
        self.decl = Declaration(self, self.declare, driving=self.DRIVING, place_after=LOAD_NOTE)
        self.decl.restore()
        self.place_values()

    def apply(self, settings: dict[str, Any] | None = None) -> None:
        self.decl.apply(settings)
        self.place_values()

    def place_values(self) -> None:
        """The values group sits right under the fields picker, not at the bottom of the node."""
        names = [c.name for c in self.root_ui_element._children]  # noqa: SLF001
        if VALUES_GROUP in names and "fields" in names:
            target = names.index("fields") + 1
            if names.index(VALUES_GROUP) != target:
                self.move_element_to_position(
                    VALUES_GROUP, target if names.index(VALUES_GROUP) > target else target - 1
                )

    # ---- the declaration -----------------------------------------------------------------------------------------

    def spec(self, entity_type: str | None = None) -> EntityTypeSpec | None:
        return self.cached_type(entity_type)[0]

    def declare(self, settings: dict[str, Any]) -> list[ParamSpec]:
        """The kit's data field specs, with a value parameter renamed `<code>__value` where the node already has a
        parameter of that name (Version's `entity` field on a node with an `entity` pin). It still writes `<code>`."""
        own = {p.name for p in self.parameters} - set(getattr(self, "decl", None) and self.decl.specs or {})
        out = []
        for spec in self.declare_fields(settings):
            if spec.group == VALUES_GROUP and spec.name in own:
                spec = spec.model_copy(update={"name": f"{spec.name}{VALUE_SUFFIX}", "field": spec.field or spec.name})
            out.append(spec)
        return out

    def declare_fields(self, settings: dict[str, Any]) -> list[ParamSpec]:
        raise NotImplementedError

    def refresh(self) -> None:
        self.set_choices("entity_type", self.entity_type_choices())
        self.set_note(LOAD_NOTE, self.loaded_text())
        self.apply()

    def load(self) -> str:
        spec = self.load_type()
        self.refresh()
        return f"Loaded {self.entity_type()}: {plural(len(spec.fields), 'field')}."

    def on_type_changed(self) -> None:
        """Override: what else changes with the entity type (Create resets its picks)."""

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if self._building or not hasattr(self, "decl"):
            return
        if parameter.name == "entity_type":
            self.on_type_changed()
            self.refresh()
        elif parameter.name == "sg":
            self.refresh()
        elif parameter.name in self.decl.driving:
            self.apply()

    def wires_changed(self, name: str, *, wired: bool) -> None:
        if hasattr(self, "decl"):
            self.decl.note_wired(name, wired=wired)

    # ---- values --------------------------------------------------------------------------------------------------

    def value_specs(self) -> dict[str, ParamSpec]:
        """Declared value parameters keyed by field code (not the multi-entity mode rows)."""
        return {
            spec.field or name: spec
            for name, spec in self.decl.specs.items()
            if spec.group == VALUES_GROUP and not name.endswith("__mode")
        }

    def raw_data(self) -> tuple[dict[str, Any], dict[str, str]]:
        """(data keyed by field code, multi-entity modes). Unset values are left out."""
        data, modes = data_values(self.decl)
        keep_empty = self.OPERATION == "update"
        specs = self.value_specs()
        out = {}
        for code, value in data.items():
            spec = specs.get(code)
            if spec is not None and spec.kind not in LIST_KINDS and isinstance(value, str):
                # A text input turns a wired list into its JSON text. Read it back as the list it was, so a list into
                # a single-value field is still a fan-out (rule 4), not one record named '["a", "b"]'.
                parsed = parse_json_text(value) if value.strip().startswith("[") else value
                value = parsed if isinstance(parsed, list) else value
            if value is None or value == [] or (value == "" and not keep_empty):
                continue
            out[code] = value
        return out, {code: mode for code, mode in modes.items() if code in out}

    def single_codes(self, data: dict[str, Any]) -> list[str]:
        """Fields that take one value: a list wired into one of them is a fan-out (rule 4). The loaded schema's kind
        wins over the parameter's, so a field that wasn't loaded when the node was built is still judged right."""
        specs = self.value_specs()
        loaded = self.run_spec()
        fields = loaded.fields if loaded is not None else {}
        out = []
        for code in data:
            kind = fields[code].kind if code in fields else (specs[code].kind if code in specs else None)
            if kind is not None and kind not in LIST_KINDS:
                out.append(code)
        return out

    def run_spec(self, entity_type: str | None = None) -> EntityTypeSpec | None:
        """The type's schema for a run: from the cache, or one schema_field_read now (cached for next time).

        Edits never call Flow Production Tracking, but a run may: a workflow opened on a machine that never pressed Load still
        sends numbers as numbers and entities as entities.
        """
        entity_type = entity_type or self.entity_type()
        spec = self.spec(entity_type)
        if spec is None and entity_type and self.handle():
            try:
                spec = self.load_type(entity_type)
            except Exception:  # noqa: BLE001 - no schema: values go as typed, and Flow Production Tracking reports bad ones
                spec = None
        return spec

    def coerce_item(self, item: dict[str, Any]) -> dict[str, Any]:
        specs = self.value_specs()
        loaded = self.run_spec()
        fields = loaded.fields if loaded is not None else {}
        return {code: coerce(value, fields.get(code) or specs.get(code)) for code, value in item.items()}

    def name_of(self, entity_type: str, data: dict[str, Any]) -> str:
        spec = self.spec(entity_type)
        name_field = spec.name_field if spec else schema.name_field(entity_type, data)
        value = data.get(name_field)
        return str(value) if isinstance(value, str | int) and value != "" else ""
