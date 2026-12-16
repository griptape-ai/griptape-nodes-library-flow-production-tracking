"""Applying a declaration to a node.

A node has driving settings (entity type, mode) and a pure `declare(settings) -> list[ParamSpec]`. `Declaration`
applies the result the same way every time:

1. A parameter with the same name and kind stays, with its value and wire. Label, tooltip, choices and default are
   refreshed in place.
2. A parameter that goes away loses its wire. A value someone set is parked in metadata and comes back if a later
   declaration has a parameter of that name that can hold it.
3. A wired parameter that would go away stays and is flagged (`flagged`), so the node can say so. It is removed
   once its wire is.
4. New parameters are built from their ParamSpec.
5. On reopen, `restore()` (called from `__init__`) rebuilds from the saved driving settings before the engine
   restores values and connections. Declared parameters are never marked "added after construction", so the
   serializer doesn't save extra adds for them.

Composition rather than a base class, so it fits any library node base:

    class ShotGridCreate(SuccessFailureNode):
        def __init__(self, name, metadata=None):
            super().__init__(name, metadata)
            self.add_parameter(...entity_type dropdown...)
            self.decl = Declaration(self, self.declare_params, driving=("entity_type",), place_after="entity_type")
            self.decl.restore()

        def after_value_set(self, parameter, value):
            super().after_value_set(parameter, value)
            if parameter.name in self.decl.driving:
                self.decl.apply()

        def after_incoming_connection(self, src, src_param, target_param):
            super().after_incoming_connection(src, src_param, target_param)
            self.decl.note_wired(target_param.name, wired=True)

        def after_incoming_connection_removed(self, src, src_param, target_param):
            super().after_incoming_connection_removed(src, src_param, target_param)
            self.decl.note_wired(target_param.name, wired=False)

This module also has the "data fields" helper for Create / Update (`data_field_specs`, `data_values`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from griptape_nodes.exe_types.core_types import Parameter, ParameterGroup, ParameterMode
from griptape_nodes.exe_types.param_types.parameter_bool import ParameterBool
from griptape_nodes.exe_types.param_types.parameter_float import ParameterFloat
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.exe_types.param_types.parameter_json import ParameterJson
from griptape_nodes.exe_types.param_types.parameter_string import ParameterString
from griptape_nodes.traits.multi_options import MultiOptions
from griptape_nodes.traits.options import Options

from .models import EntityTypeSpec, FieldKind, FieldSpec, ParamSpec

METADATA_KEY = "tracker_kit_declaration"
VALUES_GROUP = "values"
FIELDS_PARAM = "fields"
MODE_SUFFIX = "__mode"
MULTILINK_MODES = ("add", "remove", "set")

PIN = {ParameterMode.INPUT, ParameterMode.PROPERTY}
ENTITY_INPUT_TYPES = ["str", "dict", "list", "int", "json", "any"]

Declare = Callable[[dict[str, Any]], list[ParamSpec]]


# ---- values: what can be parked and restored ---------------------------------------------------------------------


def is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str | list | dict | tuple) and not value)


def is_parkable(spec: ParamSpec, value: Any) -> bool:
    """A value someone set, worth keeping when its parameter goes away. Files and outputs aren't kept."""
    if spec.output or spec.kind is FieldKind.FILE or is_empty(value):
        return False
    default = list(spec.default) if isinstance(spec.default, tuple) else spec.default
    if value == default:
        return False
    return isinstance(value, str | int | float | bool | list | dict)


def fits(spec: ParamSpec, value: Any) -> bool:
    """Whether a parked value can go into a parameter built from `spec`."""
    kind = spec.kind
    if spec.output:
        return False
    if kind in (FieldKind.TEXT, FieldKind.DATE, FieldKind.DATETIME, FieldKind.CHOICE):
        return isinstance(value, str)
    if kind is FieldKind.NUMBER:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind is FieldKind.FLOAT:
        return isinstance(value, int | float) and not isinstance(value, bool)
    if kind is FieldKind.BOOL:
        return isinstance(value, bool)
    if kind is FieldKind.MULTICHOICE:
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind is FieldKind.LINK:
        return isinstance(value, str | dict | int) and not isinstance(value, bool)
    if kind is FieldKind.MULTILINK:
        return isinstance(value, list)
    if kind in (FieldKind.JSON, FieldKind.ANY):
        return isinstance(value, dict | list | str | int | float | bool)
    return False


# ---- building parameters -----------------------------------------------------------------------------------------


def _tooltip(spec: ParamSpec) -> str:
    text = spec.tooltip or spec.label or spec.name.replace("_", " ")
    return f"{text} (required)" if spec.required else text


def build_parameter(spec: ParamSpec) -> Parameter:
    """The engine parameter for one ParamSpec."""
    tooltip = _tooltip(spec)
    display_name = spec.label or None
    kind = spec.kind
    if spec.output or kind is FieldKind.READONLY:
        return Parameter(
            name=spec.name,
            type="any",
            output_type="any",
            tooltip=tooltip,
            allowed_modes={ParameterMode.OUTPUT},
            display_name=display_name,
        )
    if kind in (FieldKind.TEXT, FieldKind.DATE, FieldKind.DATETIME):
        placeholder = {FieldKind.DATE: "YYYY-MM-DD", FieldKind.DATETIME: "YYYY-MM-DDTHH:MM:SSZ"}.get(kind)
        return ParameterString(
            name=spec.name,
            default_value=spec.default,
            tooltip=tooltip,
            placeholder_text=placeholder,
            allow_output=False,
            display_name=display_name,
        )
    if kind is FieldKind.NUMBER:
        return ParameterInt(
            name=spec.name, default_value=spec.default, tooltip=tooltip, allow_output=False, display_name=display_name
        )
    if kind is FieldKind.FLOAT:
        return ParameterFloat(
            name=spec.name, default_value=spec.default, tooltip=tooltip, allow_output=False, display_name=display_name
        )
    if kind is FieldKind.BOOL:
        return ParameterBool(
            name=spec.name,
            default_value=bool(spec.default),
            tooltip=tooltip,
            allow_output=False,
            display_name=display_name,
        )
    if kind is FieldKind.CHOICE:
        choices = list(spec.choices) or ([spec.default] if spec.default else [""])
        if spec.default is not None and spec.default not in choices:
            choices = [spec.default, *choices]
        # allow_custom: a typed or wired value that isn't listed (fields not loaded yet) is kept.
        return Parameter(
            name=spec.name,
            type="str",
            input_types=["str", "any"],
            default_value=spec.default if spec.default is not None else choices[0],
            tooltip=tooltip,
            allowed_modes=set(PIN),
            traits={Options(choices=choices, allow_custom=True)},
            display_name=display_name,
        )
    if kind is FieldKind.MULTICHOICE:
        default = list(spec.default or [])
        choices = [*default, *(c for c in spec.choices if c not in default)]
        return Parameter(
            name=spec.name,
            type="list",
            input_types=["list", "str", "json", "any"],
            default_value=default,
            tooltip=tooltip,
            allowed_modes=set(PIN),
            traits={MultiOptions(choices=choices, placeholder="Select...", allow_user_created_options=True)},
            display_name=display_name,
        )
    if kind is FieldKind.LINK:
        return Parameter(
            name=spec.name,
            type="str",
            input_types=list(ENTITY_INPUT_TYPES),
            default_value=spec.default,
            tooltip=tooltip,
            allowed_modes=set(PIN),
            ui_options={"placeholder_text": "wire an entity, or type Type:id"},
            display_name=display_name,
        )
    if kind is FieldKind.MULTILINK:
        return Parameter(
            name=spec.name,
            type="list",
            input_types=list(ENTITY_INPUT_TYPES),
            default_value=list(spec.default or []),
            tooltip=tooltip,
            allowed_modes={ParameterMode.INPUT},
            display_name=display_name,
        )
    if kind is FieldKind.FILE:
        return Parameter(
            name=spec.name,
            type="any",
            input_types=["any"],
            default_value=None,
            tooltip=tooltip,
            allowed_modes={ParameterMode.INPUT},
            display_name=display_name,
        )
    if kind is FieldKind.ANY:
        # A field nobody has loaded yet. Not ParameterJson: its JSON repair turns plain text such as "SH010" into "".
        # A str-typed input with no converter keeps typed text as text and passes wired values through unchanged.
        return Parameter(
            name=spec.name,
            type="str",
            input_types=["any"],
            default_value=spec.default,
            tooltip=tooltip,
            allowed_modes=set(PIN),
            ui_options={"placeholder_text": "value (fields not loaded: not checked)"},
            display_name=display_name,
        )
    if kind is FieldKind.JSON:
        return ParameterJson(
            name=spec.name, default_value=spec.default, tooltip=tooltip, allow_output=False, display_name=display_name
        )
    msg = f"No parameter for kind {kind!r} ({spec.name})."
    raise ValueError(msg)


def set_trait_choices(parameter: Parameter, choices: Iterable[str]) -> bool:
    """Replace the choices of a parameter's Options or MultiOptions trait and tell the editor.

    ``Parameter.ui_options`` overlays live trait state, and its setter only reports a change when the old and new
    values differ. Changing the trait first and then re-assigning ``ui_options`` therefore compares the new choices
    with themselves and sends nothing. So: snapshot first, change the trait, then record the change ourselves.
    Returns True when the choices changed.
    """
    traits = parameter.find_elements_by_type(Options) or parameter.find_elements_by_type(MultiOptions)
    if not traits:
        return False
    wanted = list(choices) or [""]
    if list(traits[0].choices) == wanted:
        return False
    before = dict(parameter.ui_options)
    traits[0].choices = wanted
    after = parameter.ui_options
    if after != before:
        parameter.track_change("ui_options", after)
    return True


def _refresh_parameter(parameter: Parameter, old: ParamSpec, new: ParamSpec) -> None:
    """Bring a kept parameter in line with its new spec without touching its value or wire."""
    parameter.tooltip = _tooltip(new)
    if new.label:
        parameter.display_name = new.label
    if new.choices != old.choices:
        set_trait_choices(parameter, new.choices)


# ---- the declaration ---------------------------------------------------------------------------------------------


@dataclass
class ApplyResult:
    kept: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)  # parked values put back
    flagged: list[str] = field(default_factory=list)  # wired, no longer declared: kept and flagged
    clashes: list[str] = field(default_factory=list)  # declared names the node already uses for its own parameters


class Declaration:
    """Keeps a node's declared parameters in line with its driving settings. See the module docstring."""

    def __init__(
        self,
        node: Any,
        declare: Declare,
        driving: Sequence[str] = (),
        *,
        key: str = METADATA_KEY,
        place_after: str | None = None,
    ) -> None:
        self.node = node
        self.declare = declare
        self.driving = tuple(driving)
        self.key = key
        self.place_after = place_after
        self.specs: dict[str, ParamSpec] = {}
        self.flagged: set[str] = set()
        self._wired: set[str] = set()
        self._groups: set[str] = set()  # groups this declaration made; dropped again when empty
        saved = node.metadata.get(key) or {}
        self.parked: dict[str, Any] = dict(saved.get("parked") or {})

    # -- settings

    def settings(self) -> dict[str, Any]:
        return {name: self.node.get_parameter_value(name) for name in self.driving}

    def saved_settings(self) -> dict[str, Any]:
        saved = self.node.metadata.get(self.key) or {}
        return dict(saved.get("settings") or {})

    # -- wires

    def note_wired(self, name: str, *, wired: bool) -> None:
        """Call from the node's connection callbacks. Unwiring a flagged parameter removes it."""
        if wired:
            self._wired.add(name)
            return
        self._wired.discard(name)
        if name in self.flagged:
            self.flagged.discard(name)
            spec = self.specs.pop(name, None)
            if spec is not None:
                self._remove(name, spec)
            self._save(self.settings())

    def wired(self) -> set[str]:
        """Inputs with an incoming wire: from the engine when the node is in a flow, plus `note_wired` calls."""
        found = set(self._wired)
        try:
            from griptape_nodes.retained_mode.events.connection_events import (
                ListConnectionsForNodeRequest,
                ListConnectionsForNodeResultSuccess,
            )
            from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

            if GriptapeNodes.ObjectManager().attempt_get_object_by_name(self.node.name) is self.node:
                result = GriptapeNodes.handle_request(ListConnectionsForNodeRequest(node_name=self.node.name))
                if isinstance(result, ListConnectionsForNodeResultSuccess):
                    found.update(c.target_parameter_name for c in result.incoming_connections)
        except Exception:  # noqa: BLE001 - no engine running (unit tests): rely on note_wired
            pass
        return found

    # -- applying

    def restore(self) -> ApplyResult:
        """From `__init__`: rebuild from the saved settings (or the current ones), flagged wired ones included."""
        saved = self.node.metadata.get(self.key) or {}
        settings = self.saved_settings() or self.settings()
        self._put_settings(settings)
        flagged = {}
        for name, raw in (saved.get("flagged") or {}).items():
            try:
                flagged[name] = ParamSpec.model_validate(raw)
            except ValueError:
                continue
        result = self._apply(self.declare(settings), settings, keep_extra=flagged)
        # A driving setting can itself be declared (the data fields picker): set it now that it exists.
        self._put_settings(settings)
        return result

    def _put_settings(self, settings: Mapping[str, Any]) -> None:
        for name, value in settings.items():
            if self.node.get_parameter_by_name(name) is not None and value is not None:
                self.node.set_parameter_value(name, value, initial_setup=True)

    def apply(self, settings: Mapping[str, Any] | None = None) -> ApplyResult:
        """Rebuild for the current (or given) driving settings."""
        resolved = dict(settings) if settings is not None else self.settings()
        return self._apply(self.declare(resolved), resolved)

    def _apply(
        self,
        new_specs: Iterable[ParamSpec],
        settings: dict[str, Any],
        keep_extra: Mapping[str, ParamSpec] | None = None,
    ) -> ApplyResult:
        result = ApplyResult()
        new: dict[str, ParamSpec] = {}
        for spec in new_specs:
            new.setdefault(spec.name, spec)
        wired = self.wired()

        for name, old in list(self.specs.items()):
            spec = new.get(name)
            parameter = self.node.get_parameter_by_name(name)
            if parameter is None:
                self.specs.pop(name)
                self.flagged.discard(name)
                continue
            if spec is not None and spec.signature() == old.signature():
                _refresh_parameter(parameter, old, spec)
                self.specs[name] = spec
                self.flagged.discard(name)
                result.kept.append(name)
            elif name in wired:
                self.flagged.add(name)
                result.flagged.append(name)
            else:
                self._remove(name, old)
                self.specs.pop(name)
                self.flagged.discard(name)
                result.removed.append(name)

        # Flagged parameters saved with the workflow: rebuild them so the engine can restore their wires.
        for name, spec in (keep_extra or {}).items():
            if name in new or name in self.specs or self.node.get_parameter_by_name(name) is not None:
                continue
            self._add(spec)
            self.specs[name] = spec
            self.flagged.add(name)
            result.flagged.append(name)

        for name, spec in new.items():
            if name in self.specs:
                continue
            if self.node.get_parameter_by_name(name) is not None:
                result.clashes.append(name)
                continue
            self._add(spec)
            self.specs[name] = spec
            result.added.append(name)
            if name in self.parked and fits(spec, self.parked[name]):
                self.node.set_parameter_value(name, self.parked.pop(name))
                result.restored.append(name)

        self._place(list(new))
        self._drop_empty_groups()
        self._mark_as_constructed()
        self._save(settings)
        return result

    def _add(self, spec: ParamSpec) -> None:
        parameter = build_parameter(spec)
        if spec.group:
            if self.node.get_group_by_name_or_element_id(spec.group) is None:
                self.node.add_node_element(
                    ParameterGroup(name=spec.group, collapsed=False, ui_options={"display_name": spec.group})
                )
                self._groups.add(spec.group)
            parameter.parent_element_name = spec.group
        self.node.add_parameter(parameter)

    def _remove(self, name: str, spec: ParamSpec) -> None:
        """Drop the parameter's wires and the parameter, parking a value someone set."""
        value = self.node.get_parameter_value(name)
        if is_parkable(spec, value):
            self.parked[name] = value
        self._delete_connections(name)
        self._wired.discard(name)
        parameter = self.node.get_parameter_by_name(name)
        self.node.parameter_values.pop(name, None)
        self.node.parameter_output_values.pop(name, None)
        if parameter is not None:
            self.node.remove_parameter_element(parameter)

    def _delete_connections(self, name: str) -> None:
        try:
            from griptape_nodes.retained_mode.events.connection_events import (
                DeleteConnectionRequest,
                ListConnectionsForNodeRequest,
                ListConnectionsForNodeResultSuccess,
            )
            from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

            if GriptapeNodes.ObjectManager().attempt_get_object_by_name(self.node.name) is not self.node:
                return
            result = GriptapeNodes.handle_request(ListConnectionsForNodeRequest(node_name=self.node.name))
        except Exception:  # noqa: BLE001 - no engine running
            return
        if not isinstance(result, ListConnectionsForNodeResultSuccess):
            return
        for incoming in result.incoming_connections:
            if incoming.target_parameter_name == name:
                GriptapeNodes.handle_request(
                    DeleteConnectionRequest(
                        source_node_name=incoming.source_node_name,
                        source_parameter_name=incoming.source_parameter_name,
                        target_node_name=self.node.name,
                        target_parameter_name=name,
                    )
                )
        for outgoing in result.outgoing_connections:
            if outgoing.source_parameter_name == name:
                GriptapeNodes.handle_request(
                    DeleteConnectionRequest(
                        source_node_name=self.node.name,
                        source_parameter_name=name,
                        target_node_name=outgoing.target_node_name,
                        target_parameter_name=outgoing.target_parameter_name,
                    )
                )

    def _place(self, order: list[str]) -> None:
        """Ungrouped declared parameters directly after `place_after`, in declaration order; groups in order too."""
        root_children = self.node.root_ui_element._children  # noqa: SLF001
        if self.place_after:
            previous = self.place_after
            for name in [n for n in order if n in self.specs and not self.specs[n].group]:
                names = [c.name for c in root_children]
                if previous not in names or name not in names:
                    break
                index, previous_index = names.index(name), names.index(previous)
                target = previous_index + 1 if index > previous_index else previous_index
                if index != target:
                    self.node.move_element_to_position(name, target)
                previous = name
        groups = {self.specs[n].group for n in order if n in self.specs and self.specs[n].group}
        for group_name in groups:
            group = self.node.get_group_by_name_or_element_id(group_name)
            if group is None:
                continue
            children = list(group._children)  # noqa: SLF001
            rank = {n: i for i, n in enumerate(order)}
            wanted = sorted(children, key=lambda c: rank.get(c.name, len(rank)))
            if [c.name for c in wanted] != [c.name for c in children]:
                for child in children:
                    group.remove_child(child)
                for child in wanted:
                    group.add_child(child)

    def _drop_empty_groups(self) -> None:
        for group in self.node.root_ui_element.find_elements_by_type(ParameterGroup):
            if group.name in self._groups and not group.find_elements_by_type(Parameter):
                self._groups.discard(group.name)
                self.node.remove_node_element(group)

    def _mark_as_constructed(self) -> None:
        for name in self.specs:
            self.node.parameters_added_after_construction.discard(name)

    def _save(self, settings: Mapping[str, Any]) -> None:
        self.node.metadata[self.key] = {
            "settings": dict(settings),
            "parked": dict(self.parked),
            "flagged": {name: self.specs[name].model_dump(mode="json") for name in sorted(self.flagged)},
        }

    # -- reading

    def values(self) -> dict[str, Any]:
        """Current values of the declared inputs (flagged ones included), keyed by parameter name."""
        return {name: self.node.get_parameter_value(name) for name, spec in self.specs.items() if not spec.output}


# ---- data fields (Create / Update) -------------------------------------------------------------------------------


def mode_param_name(code: str) -> str:
    """The `<field> mode` parameter of a multi-entity field on Update."""
    return f"{code}{MODE_SUFFIX}"


def locked_fields(entity: EntityTypeSpec | None, operation: str) -> list[str]:
    """Fields Create always sends: the type's required fields, which can't be unpicked."""
    if entity is None or operation != "create":
        return []
    return entity.required_codes()


def default_fields(entity: EntityTypeSpec | None, operation: str) -> list[str]:
    """What Create starts with: required fields and the name field."""
    if entity is None or operation != "create":
        return []
    codes = locked_fields(entity, operation)
    if entity.name_field in entity.fields and entity.name_field not in codes:
        codes.append(entity.name_field)
    return codes


def enforce_locked(picked: Any, entity: EntityTypeSpec | None, operation: str) -> list[str]:
    """`picked` as a list of codes with every locked field present (put back at the front if someone unpicked it)."""
    if isinstance(picked, str):
        picked = [p.strip() for p in picked.split(",")]
    codes = [str(p) for p in (picked or []) if str(p).strip()]
    locked = locked_fields(entity, operation)
    return [*(c for c in locked if c not in codes), *dict.fromkeys(codes)]


def _value_spec(code: str, field_spec: FieldSpec | None, required: bool) -> ParamSpec:
    if field_spec is None:
        # Not loaded (or a typed code): take anything, the tracker checks it.
        return ParamSpec(
            name=code,
            kind=FieldKind.ANY,
            label=code,
            tooltip=f"{code}: fields not loaded, value not checked",
            group=VALUES_GROUP,
            field=code,
        )
    native = f" ({field_spec.native_type})" if field_spec.native_type else ""
    return ParamSpec(
        name=code,
        kind=field_spec.kind,
        label=field_spec.label or code,
        tooltip=f"{field_spec.label or code}: {code}{native}",
        required=required,
        default=field_spec.default,
        choices=tuple(field_spec.choice_values()),
        link_types=tuple(field_spec.link_types),
        group=VALUES_GROUP,
        field=code,
    )


def data_field_specs(
    entity: EntityTypeSpec | None,
    picked: Any,
    operation: str,
    *,
    param_name: str = FIELDS_PARAM,
) -> list[ParamSpec]:
    """The `fields` picker plus one parameter per picked field under "values".

    `operation` is "create" or "update". Create's required fields are always picked. A multi-entity field on
    Update also gets a `<field>__mode` parameter (add / remove / set, default add). Read-only fields are never
    offered. Codes that aren't loaded get an any-value input (typed text stays text).
    """
    codes = enforce_locked(picked, entity, operation)
    writable = entity.writable_codes() if entity is not None else []
    locked = set(locked_fields(entity, operation))
    defaults = default_fields(entity, operation)
    picker = ParamSpec(
        name=param_name,
        kind=FieldKind.MULTICHOICE,
        label=param_name,
        tooltip="Fields to send. Each one adds its own input under values."
        + (f" Required: {', '.join(sorted(locked))}." if locked else ""),
        default=defaults,
        choices=tuple(writable),
    )
    specs = [picker]
    for code in codes:
        field_spec = entity.fields.get(code) if entity is not None else None
        if field_spec is not None and not field_spec.writable:
            continue
        specs.append(_value_spec(code, field_spec, code in locked))
        if operation == "update" and field_spec is not None and field_spec.kind is FieldKind.MULTILINK:
            specs.append(
                ParamSpec(
                    name=mode_param_name(code),
                    kind=FieldKind.CHOICE,
                    label=f"{code} mode",
                    tooltip=f"add: link these too. remove: unlink these. set: replace all links on {code}.",
                    default="add",
                    choices=MULTILINK_MODES,
                    group=VALUES_GROUP,
                    field=code,
                )
            )
    return specs


def data_values(declaration: Declaration) -> tuple[dict[str, Any], dict[str, str]]:
    """(the `data` dict keyed by field code, multi-entity modes keyed by field code) from a node's value parameters."""
    data: dict[str, Any] = {}
    modes: dict[str, str] = {}
    for name, spec in declaration.specs.items():
        if spec.group != VALUES_GROUP or spec.output:
            continue
        value = declaration.node.get_parameter_value(name)
        if name.endswith(MODE_SUFFIX) and spec.kind is FieldKind.CHOICE:
            modes[spec.field] = str(value or "add")
        else:
            data[spec.field or name] = value
    return data, modes
