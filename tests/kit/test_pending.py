import pytest
from flow_tracking._kit.errors import PendingEntityError
from flow_tracking._kit.pending import (
    find_pending,
    is_pending,
    is_staged,
    make_pending,
    make_staged,
    pending_node,
    require_real,
)
from flow_tracking._kit.run import FTRACK_LABELS, SHOTGRID_LABELS


def test_shapes():
    p = make_pending("Note", "ShotGrid Create", 2)
    assert p == {"type": "Note", "id": None, "pending": "ShotGrid Create:2"}
    s = make_staged("Shot", "abc-123", name="SH090")
    assert s == {"type": "Shot", "id": "abc-123", "pending": "staged", "name": "SH090"}
    assert is_pending(p) and is_pending(s)
    assert is_staged(s) and not is_staged(p)
    assert not is_pending({"type": "Shot", "id": 1})
    assert pending_node(p) == "ShotGrid Create"
    assert pending_node(s) is None
    assert pending_node(make_pending("Note", "Create: a:b", 1)) == "Create: a:b"


def test_find_pending_walks_nested_values():
    p = make_pending("Shot", "Create Shot", 1)
    requests = [{"request_type": "create", "entity_type": "Task", "data": {"entity": p, "content": "comp"}}]
    assert list(find_pending(requests)) == [p]
    assert list(find_pending([["entity", "is", p]])) == [p]
    assert list(find_pending({"type": "Shot", "id": 1})) == []


def test_require_real_names_the_node_to_run_first():
    p = make_pending("Note", "ShotGrid Create", 1)
    with pytest.raises(PendingEntityError) as err:
        require_real(p, input_name="entity", labels=SHOTGRID_LABELS)
    assert str(err.value) == (
        "Not executed: entity is still a pending Note from ShotGrid Create. "
        "Set ShotGrid Create to execute and run it first."
    )
    require_real({"type": "Note", "id": 5}, input_name="entity", labels=SHOTGRID_LABELS)


def test_staged_entities_need_allow_staged():
    s = make_staged("Shot", "abc")
    with pytest.raises(PendingEntityError, match="Not committed: parent is a staged Shot"):
        require_real([s], input_name="parent", labels=FTRACK_LABELS)
    require_real([s], input_name="parent", labels=FTRACK_LABELS, allow_staged=True)
