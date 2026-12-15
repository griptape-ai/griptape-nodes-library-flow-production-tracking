"""Every node follows docs/kit/NODE-LAYOUT.md: shared names, the Write group's order, outputs' order, no calls pin."""

from __future__ import annotations

from flow_tracking.batch import FlowBatch
from flow_tracking.create import FlowCreate
from flow_tracking.files import FlowFiles
from flow_tracking.session import FlowSession
from flow_tracking.update import FlowUpdate

WRITE = ["run", "max_writes", "one_per_item", "write_again", "if_exists", "combine_lists"]


def names(node) -> list[str]:
    return [p.name for p in node.parameters]


def in_order(node, wanted: list[str]) -> list[str]:
    return [n for n in names(node) if n in wanted]


def test_no_node_has_a_calls_output(fake) -> None:
    for cls in (FlowSession, FlowCreate, FlowUpdate, FlowBatch, FlowFiles):
        assert "calls" not in names(cls(name="n")), cls.__name__


def test_write_groups_keep_the_shared_order(fake) -> None:
    assert in_order(FlowCreate(name="c"), WRITE) == [
        "run",
        "max_writes",
        "one_per_item",
        "write_again",
        "if_exists",
    ]
    assert in_order(FlowUpdate(name="u"), WRITE) == ["run", "max_writes", "one_per_item", "write_again"]
    assert in_order(FlowFiles(name="f"), WRITE) == ["run", "max_writes", "one_per_item", "write_again"]
    assert in_order(FlowBatch(name="b"), WRITE) == ["run", "max_writes", "write_again"]


def test_outputs_keep_the_shared_order(fake) -> None:
    assert in_order(FlowCreate(name="c"), ["requests", "entity", "entities"]) == ["requests", "entity", "entities"]
    assert in_order(FlowBatch(name="b"), ["entities", "entity"]) == ["entity", "entities"]
    files = FlowFiles(name="f")
    assert in_order(files, ["mode", "entity", "file", "field_name", "display_name"]) == [
        "mode",
        "entity",
        "file",
        "field_name",
        "display_name",
    ]
    assert in_order(files, ["attachment", "attachments"]) == ["attachment", "attachments"]


def test_session_order(fake) -> None:
    wanted = ["project", "writes_allowed_in", "load_entity_types", "run_limit", "sg"]
    assert in_order(FlowSession(name="s"), wanted) == wanted
