"""set_trait_choices must reach the editor: the change is recorded on the parameter and queued on its node."""

from flow_tracking._kit.declare import set_trait_choices
from griptape_nodes.exe_types.core_types import Parameter
from griptape_nodes.exe_types.node_types import DataNode
from griptape_nodes.traits.multi_options import MultiOptions
from griptape_nodes.traits.options import Options


class _Node(DataNode):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_parameter(
            Parameter(
                name="fields",
                type="list",
                default_value=[],
                tooltip="t",
                traits={MultiOptions(choices=["code"], allow_user_created_options=True)},
            )
        )
        self.add_parameter(
            Parameter(
                name="entity_type",
                type="str",
                default_value="Shot",
                tooltip="t",
                traits={Options(choices=["Shot"], allow_custom=True)},
            )
        )


def _flushed(node: _Node) -> _Node:
    for p in node.parameters:
        p.get_changes().clear()
    node._tracked_parameters.clear()
    return node


def test_multi_options_choices_are_sent():
    node = _flushed(_Node(name="n"))
    param = node.get_parameter_by_name("fields")
    assert set_trait_choices(param, ["code", "sg_status_list", "sg_cut_in"])
    sent = param.get_changes()["ui_options"]["multi_options"]["choices"]
    assert sent == ["code", "sg_status_list", "sg_cut_in"]
    assert param in node._tracked_parameters


def test_options_choices_are_sent():
    node = _flushed(_Node(name="n"))
    param = node.get_parameter_by_name("entity_type")
    assert set_trait_choices(param, ["Shot", "Version", "CustomEntity01"])
    assert param.get_changes()["ui_options"]["simple_dropdown"] == ["Shot", "Version", "CustomEntity01"]


def test_same_choices_send_nothing():
    node = _flushed(_Node(name="n"))
    param = node.get_parameter_by_name("fields")
    assert not set_trait_choices(param, ["code"])
    assert "ui_options" not in param.get_changes()


def test_the_old_pattern_sends_nothing():
    """Documents the engine behaviour this helper works around."""
    node = _flushed(_Node(name="n"))
    param = node.get_parameter_by_name("fields")
    param.find_elements_by_type(MultiOptions)[0].choices = ["code", "x"]
    param.ui_options = {**param.ui_options}
    assert "ui_options" not in param.get_changes()
