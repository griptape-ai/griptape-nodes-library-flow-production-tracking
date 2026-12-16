"""Declaration rules on real engine nodes (no flow, no tracker)."""

from typing import Any

import pytest
from flow_tracking._kit.declare import (
    METADATA_KEY,
    VALUES_GROUP,
    Declaration,
    build_parameter,
    data_field_specs,
    data_values,
    enforce_locked,
    fits,
    is_parkable,
    mode_param_name,
)
from flow_tracking._kit.models import EntityTypeSpec, FieldKind, ParamSpec
from griptape_nodes.exe_types.core_types import Parameter, ParameterGroup, ParameterMode
from griptape_nodes.exe_types.node_types import DataNode
from griptape_nodes.traits.multi_options import MultiOptions
from griptape_nodes.traits.options import Options

T = FieldKind
TABLE = {
    "Shot": [
        ParamSpec(name="project", kind=T.LINK),
        ParamSpec(name="status", kind=T.CHOICE, choices=("ip", "fin"), default="ip"),
        ParamSpec(name="cut_in", kind=T.NUMBER),
    ],
    "Task": [
        ParamSpec(name="project", kind=T.LINK, required=True),
        ParamSpec(name="status", kind=T.CHOICE, choices=("wtg", "ip", "fin"), default="wtg"),
        ParamSpec(name="cut_in", kind=T.TEXT),  # same name, other kind
        ParamSpec(name="content", kind=T.TEXT),
    ],
    "Clash": [ParamSpec(name="entity_type", kind=T.TEXT), ParamSpec(name="content", kind=T.TEXT)],
    "Empty": [],
}


class Toy(DataNode):
    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_parameter(
            Parameter(
                name="entity_type",
                type="str",
                default_value="Shot",
                tooltip="type",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={Options(choices=list(TABLE), allow_custom=True)},
            )
        )
        self.add_parameter(Parameter(name="tail", type="str", tooltip="static", allowed_modes={ParameterMode.OUTPUT}))
        self.decl = Declaration(self, self.declare, driving=("entity_type",), place_after="entity_type")
        self.decl.restore()

    def declare(self, settings: dict[str, Any]) -> list[ParamSpec]:
        return TABLE.get(settings.get("entity_type") or "Shot", [])

    def process(self) -> None:
        pass


def names(node) -> list[str]:
    return [p.name for p in node.parameters if not p.name.startswith("exec_")]


def switch(node: Toy, entity_type: str):
    node.set_parameter_value("entity_type", entity_type)
    return node.decl.apply()


def test_builds_the_default_declaration():
    node = Toy("toy")
    assert names(node)[:4] == ["entity_type", "project", "status", "cut_in"]
    assert node.metadata[METADATA_KEY] == {"settings": {"entity_type": "Shot"}, "parked": {}, "flagged": {}}


def test_switch_keeps_same_name_and_kind_and_parks_the_rest():
    node = Toy("toy")
    node.set_parameter_value("project", {"type": "Project", "id": 101})
    node.set_parameter_value("cut_in", 1001)
    project_param = node.get_parameter_by_name("project")

    result = switch(node, "Task")
    assert result.kept == ["project", "status"]
    assert result.removed == ["cut_in"]
    assert result.added == ["cut_in", "content"]
    assert node.get_parameter_by_name("project") is project_param
    assert node.get_parameter_value("project") == {"type": "Project", "id": 101}
    assert node.metadata[METADATA_KEY]["parked"] == {"cut_in": 1001}
    # the parked int doesn't fit the new text cut_in, so it stays parked
    assert node.get_parameter_value("cut_in") in (None, "")

    result = switch(node, "Shot")
    assert "cut_in" in result.restored
    assert node.get_parameter_value("cut_in") == 1001
    assert node.metadata[METADATA_KEY]["parked"] == {}


def test_kept_parameters_are_refreshed_in_place():
    node = Toy("toy")
    switch(node, "Task")
    status = node.get_parameter_by_name("status")
    assert status.find_elements_by_type(Options)[0].choices == ["wtg", "ip", "fin"]
    assert "(required)" in node.get_parameter_by_name("project").tooltip


def test_wired_parameters_stay_and_are_flagged_until_unwired():
    node = Toy("toy")
    switch(node, "Task")
    node.decl.note_wired("content", wired=True)
    result = switch(node, "Shot")
    assert result.flagged == ["content"]
    assert node.get_parameter_by_name("content") is not None
    assert "content" in node.metadata[METADATA_KEY]["flagged"]

    node.decl.note_wired("content", wired=False)
    assert node.get_parameter_by_name("content") is None
    assert node.metadata[METADATA_KEY]["flagged"] == {}


def test_flagged_parameter_comes_back_unflagged_when_declared_again():
    node = Toy("toy")
    switch(node, "Task")
    node.decl.note_wired("content", wired=True)
    switch(node, "Shot")
    result = switch(node, "Task")
    assert "content" in result.kept
    assert node.decl.flagged == set()


def test_reopen_rebuilds_before_values_restore():
    node = Toy("toy")
    switch(node, "Task")
    node.decl.note_wired("content", wired=True)
    switch(node, "Shot")
    node.set_parameter_value("cut_in", 7)
    switch(node, "Empty")

    reopened = Toy("toy2", metadata=dict(node.metadata))
    assert reopened.get_parameter_value("entity_type") == "Empty"
    assert reopened.get_parameter_by_name("content") is not None  # flagged: rebuilt so its wire can be restored
    assert reopened.decl.flagged == {"content"}
    assert reopened.decl.parked == {"cut_in": 7}
    assert not set(reopened.decl.specs) & reopened.parameters_added_after_construction


def test_declared_parameters_are_never_marked_as_added():
    node = Toy("toy")
    switch(node, "Task")
    assert not {"project", "status", "cut_in", "content"} & node.parameters_added_after_construction


def test_clash_with_a_static_parameter_is_reported_not_replaced():
    node = Toy("toy")
    result = switch(node, "Clash")
    assert result.clashes == ["entity_type"]
    assert node.get_parameter_by_name("entity_type").type == "str"
    assert "content" in result.added


def test_placed_right_after_the_anchor():
    node = Toy("toy")
    switch(node, "Task")
    order = names(node)
    start = order.index("entity_type")
    assert order[start + 1 : start + 5] == ["project", "status", "cut_in", "content"]
    assert order.index("tail") > start + 4


# ---- parameters per kind ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "ptype"),
    [
        (T.TEXT, "str"),
        (T.DATE, "str"),
        (T.DATETIME, "str"),
        (T.NUMBER, "int"),
        (T.FLOAT, "float"),
        (T.BOOL, "bool"),
        (T.CHOICE, "str"),
        (T.MULTICHOICE, "list"),
        (T.LINK, "str"),
        (T.MULTILINK, "list"),
        (T.FILE, "any"),
        (T.JSON, "json"),
    ],
)
def test_build_parameter_per_kind(kind, ptype):
    parameter = build_parameter(ParamSpec(name="x", kind=kind, choices=("a", "b")))
    assert parameter.type == ptype
    assert ParameterMode.INPUT in parameter.allowed_modes
    assert ParameterMode.OUTPUT not in parameter.allowed_modes


def test_choice_allows_custom_and_multichoice_allows_user_options():
    choice = build_parameter(ParamSpec(name="s", kind=T.CHOICE, choices=("ip",), default="rev"))
    options = choice.find_elements_by_type(Options)[0]
    assert options.allow_custom and options.choices == ["rev", "ip"]
    multi = build_parameter(ParamSpec(name="m", kind=T.MULTICHOICE, choices=("a", "b"), default=["b"]))
    assert multi.find_elements_by_type(MultiOptions)[0].allow_user_created_options
    assert multi.find_elements_by_type(MultiOptions)[0].choices == ["b", "a"]


def test_outputs_and_readonly_are_output_only():
    for spec in (ParamSpec(name="o", kind=T.TEXT, output=True), ParamSpec(name="r", kind=T.READONLY)):
        assert build_parameter(spec).allowed_modes == {ParameterMode.OUTPUT}


@pytest.mark.parametrize(
    ("kind", "value", "ok"),
    [
        (T.TEXT, "a", True),
        (T.TEXT, 1, False),
        (T.NUMBER, 3, True),
        (T.NUMBER, True, False),
        (T.FLOAT, 3, True),
        (T.BOOL, False, True),
        (T.CHOICE, "custom", True),
        (T.MULTICHOICE, ["a"], True),
        (T.MULTICHOICE, [1], False),
        (T.LINK, {"type": "Shot", "id": 1}, True),
        (T.MULTILINK, [], True),
        (T.FILE, "/tmp/x", False),
        (T.JSON, {"a": 1}, True),
    ],
)
def test_fits(kind, value, ok):
    assert fits(ParamSpec(name="x", kind=kind), value) is ok


def test_is_parkable():
    assert is_parkable(ParamSpec(name="x", kind=T.TEXT), "hi")
    assert not is_parkable(ParamSpec(name="x", kind=T.TEXT, default="d"), "d")
    assert not is_parkable(ParamSpec(name="x", kind=T.TEXT), "")
    assert not is_parkable(ParamSpec(name="x", kind=T.FILE), "/tmp/a.png")
    assert not is_parkable(ParamSpec(name="x", kind=T.TEXT, output=True), "out")


# ---- data fields --------------------------------------------------------------------------------------------------


def test_create_starts_with_required_and_name_field(shot: EntityTypeSpec):
    specs = data_field_specs(shot, None, "create")
    picker = specs[0]
    assert picker.name == "fields" and picker.kind is T.MULTICHOICE
    assert picker.default == ["code", "project"]
    assert "created_at" not in picker.choices and "open_notes_count" not in picker.choices
    values = specs[1:]
    assert [s.name for s in values] == ["code", "project"]
    assert all(s.group == VALUES_GROUP and s.required for s in values)


def test_required_fields_cannot_be_unpicked(shot: EntityTypeSpec):
    assert enforce_locked(["sg_status_list"], shot, "create") == ["code", "project", "sg_status_list"]
    assert enforce_locked("sg_status_list, code", shot, "create") == ["project", "sg_status_list", "code"]
    assert enforce_locked(["sg_status_list"], shot, "update") == ["sg_status_list"]


def test_picked_fields_get_inputs_for_their_kind(shot: EntityTypeSpec):
    specs = {
        s.name: s for s in data_field_specs(shot, ["sg_status_list", "assets", "created_at", "custom_x"], "update")
    }
    assert specs["sg_status_list"].kind is T.CHOICE and specs["sg_status_list"].choices == ("ip", "fin")
    assert specs["assets"].kind is T.MULTILINK and specs["assets"].link_types == ("Asset",)
    mode = specs[mode_param_name("assets")]
    assert mode.choices == ("add", "remove", "set") and mode.default == "add" and mode.field == "assets"
    assert "created_at" not in specs  # read-only: never written
    assert specs["custom_x"].kind is T.ANY  # not loaded: any value, checked by the tracker
    assert mode_param_name("assets") not in {s.name for s in data_field_specs(shot, ["assets"], "create")}


class DataToy(DataNode):
    def __init__(self, name: str, schema: EntityTypeSpec, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.schema = schema
        self.decl = Declaration(self, self.declare, driving=("fields",))
        self.decl.restore()

    def declare(self, settings: dict[str, Any]) -> list[ParamSpec]:
        return data_field_specs(self.schema, settings.get("fields"), "update")

    def process(self) -> None:
        pass


def test_data_fields_on_a_node(shot: EntityTypeSpec):
    node = DataToy("upd", shot)
    assert node.get_group_by_name_or_element_id(VALUES_GROUP) is None  # nothing picked yet: no empty group
    node.set_parameter_value("fields", ["sg_status_list", "assets"])
    node.decl.apply()
    group = node.get_group_by_name_or_element_id(VALUES_GROUP)
    assert isinstance(group, ParameterGroup)
    assert [c.name for c in group.find_elements_by_type(Parameter)] == [
        "sg_status_list",
        "assets",
        mode_param_name("assets"),
    ]
    node.set_parameter_value("sg_status_list", "fin")
    node.set_parameter_value("assets", [{"type": "Asset", "id": 1}])
    node.set_parameter_value(mode_param_name("assets"), "set")
    data, modes = data_values(node.decl)
    assert data == {"sg_status_list": "fin", "assets": [{"type": "Asset", "id": 1}]}
    assert modes == {"assets": "set"}

    # unpick: typed value parked, comes back when picked again
    node.set_parameter_value("fields", ["assets"])
    node.decl.apply()
    assert node.get_parameter_by_name("sg_status_list") is None
    assert node.decl.parked["sg_status_list"] == "fin"

    reopened = DataToy("upd2", shot, metadata=dict(node.metadata))
    assert reopened.get_parameter_value("fields") == ["assets"]
    assert reopened.get_parameter_by_name("assets") is not None
    reopened.set_parameter_value("fields", ["assets", "sg_status_list"])
    reopened.decl.apply()
    assert reopened.get_parameter_value("sg_status_list") == "fin"

    reopened.set_parameter_value("fields", [])
    reopened.decl.apply()
    assert reopened.get_group_by_name_or_element_id(VALUES_GROUP) is None


def test_unloaded_field_keeps_typed_text_and_wired_values(shot: EntityTypeSpec):
    """Regression: a field that isn't loaded used a JSON input, whose repair turned plain text into ""."""
    node = DataToy(name="toy_any", schema=shot)
    node.set_parameter_value("fields", ["custom_x"])
    node.decl.apply()
    param = node.get_parameter_by_name("custom_x")
    assert param is not None and param.type == "str" and "any" in param.input_types
    node.set_parameter_value("custom_x", "SH010")
    assert node.get_parameter_value("custom_x") == "SH010"
    node.set_parameter_value("custom_x", {"type": "Sequence", "id": 24})
    assert node.get_parameter_value("custom_x") == {"type": "Sequence", "id": 24}
