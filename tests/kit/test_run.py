import pytest
from flow_tracking._kit.errors import FanOutError, ProjectScopeError, RunLimitError, RunModeError, WriteLimitError
from flow_tracking._kit.models import Ref
from flow_tracking._kit.run import (
    FTRACK_LABELS,
    SHOTGRID_LABELS,
    RunBudget,
    RunMode,
    WriteGuard,
    check_project_scope,
    parse_write_projects,
    same_project,
)

DEMO = Ref(type="Project", id=101, name="Demo")


def guard(mode=RunMode.NOW, **kw):
    return WriteGuard(node="ShotGrid Create", mode=mode, labels=SHOTGRID_LABELS, **kw)


# ---- labels


def test_labels_per_library():
    assert SHOTGRID_LABELS.choices() == ["dry run", "execute", "batch"]
    assert FTRACK_LABELS.choices() == ["dry run", "commit", "stage"]
    assert SHOTGRID_LABELS.default == "dry run"
    assert SHOTGRID_LABELS.choices((RunMode.DRY, RunMode.NOW)) == ["dry run", "execute"]


@pytest.mark.parametrize("value", ["execute", "Execute", "now", "NOW", RunMode.NOW])
def test_parse_accepts_labels_values_and_names(value):
    assert SHOTGRID_LABELS.parse(value) is RunMode.NOW


def test_parse_rejects_unknown_and_unoffered():
    with pytest.raises(RunModeError, match="Use one of: dry run, execute, batch"):
        SHOTGRID_LABELS.parse("commit")
    with pytest.raises(RunModeError, match="ShotGrid Files doesn't offer it"):
        SHOTGRID_LABELS.parse("batch", offered=(RunMode.DRY, RunMode.NOW), node="ShotGrid Files")
    assert FTRACK_LABELS.parse("stage") is RunMode.DEFER


# ---- fan-out


def test_single_values_pass_through():
    assert guard().expand({"entity": {"type": "Shot", "id": 1}, "code": "x"}, ["entity"], one_per_item=False) == [
        {"entity": {"type": "Shot", "id": 1}, "code": "x"}
    ]


def test_list_of_one_is_that_value():
    out = guard().expand({"entity": [{"type": "Shot", "id": 1}]}, ["entity"], one_per_item=False)
    assert out == [{"entity": {"type": "Shot", "id": 1}}]


def test_list_into_single_input_is_an_error():
    shots = [{"type": "Shot", "id": i} for i in range(87)]
    with pytest.raises(FanOutError) as err:
        guard().expand({"entity": shots}, ["entity"], one_per_item=False, noun="Versions")
    assert 'got a list of 87. Turn on "one per item" to make 87 Versions' in str(err.value)


def test_one_per_item_expands_and_repeats_singles():
    out = guard().expand({"entity": [1, 2, 3], "code": "v001"}, ["entity", "code"], one_per_item=True)
    assert out == [{"entity": 1, "code": "v001"}, {"entity": 2, "code": "v001"}, {"entity": 3, "code": "v001"}]


def test_one_per_item_zips_lists_of_same_length():
    out = guard().expand({"entity": [1, 2], "code": ["a", "b"]}, ["entity", "code"], one_per_item=True)
    assert out == [{"entity": 1, "code": "a"}, {"entity": 2, "code": "b"}]
    with pytest.raises(FanOutError, match="entity has 2, code has 3"):
        guard().expand({"entity": [1, 2], "code": ["a", "b", "c"]}, ["entity", "code"], one_per_item=True)


def test_lists_into_list_inputs_are_not_fan_out():
    out = guard().expand({"assets": [1, 2, 3]}, ["entity"], one_per_item=False)
    assert out == [{"assets": [1, 2, 3]}]


def test_empty_list():
    assert guard().expand({"entity": []}, ["entity"], one_per_item=True) == []
    assert guard().expand({"entity": []}, ["entity"], one_per_item=False) == [{"entity": None}]


# ---- write limits


def test_max_writes_stops_now_only():
    with pytest.raises(WriteLimitError) as err:
        guard().check_count(87, call="creates", narrow="narrow the Find")
    assert str(err.value) == (
        "Stopped before writing: 87 creates is over max writes (10). Raise max writes to execute them, "
        "or narrow the Find."
    )
    guard(RunMode.DRY).check_count(87)
    guard(RunMode.DEFER).check_count(87)
    assert guard(RunMode.DRY).limit_note(87, "creates") == "execute would stop: 87 creates is over max writes (10)."
    assert guard(RunMode.DRY).limit_note(3) == ""


def test_run_total_is_shared():
    budget = RunBudget(total=12, session_label="ShotGrid Session")
    guard().check_count(10, budget=budget)
    with pytest.raises(RunLimitError) as err:
        guard().check_count(3, budget=budget)
    assert "has 2 of its 12 left. Raise the run limit on ShotGrid Session" in str(err.value)
    assert budget.used == 10
    budget.release(4)
    assert budget.remaining == 6


def test_dry_run_does_not_spend_budget():
    budget = RunBudget(total=5)
    guard(RunMode.DRY).check_count(50, budget=budget)
    assert budget.used == 0


# ---- project scope


def test_parse_write_projects():
    assert parse_write_projects(" Demo, 101 ,,") == ["Demo", "101"]
    assert parse_write_projects(None) == []


def test_same_project_by_id_or_name():
    assert same_project(DEMO, {"type": "Project", "id": 101})
    assert same_project(DEMO, "demo")
    assert same_project(DEMO, 101)
    assert not same_project(DEMO, {"type": "Project", "id": 102, "name": "Demo"})


def test_write_outside_session_project_is_refused():
    with pytest.raises(ProjectScopeError) as err:
        guard(session_project=DEMO).check_project({"type": "Project", "id": 9, "name": "Other"})
    assert str(err.value) == "Refused: Other isn't one of this session's writable projects (Demo)."
    guard(session_project=DEMO).check_project(DEMO)
    guard(session_project=DEMO).check_project(None)


def test_allow_list_narrows_writes():
    g = guard(session_project=Ref(type="Project", id=9, name="Other"), allowed_projects=["Demo"])
    with pytest.raises(ProjectScopeError) as err:
        g.check_project()
    assert "SHOTGRID_WRITE_PROJECTS only allows writes to Demo" in str(err.value)
    guard(session_project=DEMO, allowed_projects=["101"]).check_project()


def test_no_session_project_is_refused():
    with pytest.raises(ProjectScopeError, match="Pick a project on the Session node"):
        check_project_scope(None, None)
