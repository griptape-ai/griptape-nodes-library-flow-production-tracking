"""Find's match inputs (a wired filter value) and the matched output (results joined back onto the wired records)."""

from __future__ import annotations

import pytest
from flow_tracking._kit.errors import PendingEntityError
from flow_tracking.find import FlowFind, field_table
from flow_tracking.match import attach, match_filter, match_items

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, SCHEMA, FakeShotgun


@pytest.fixture
def tasks(fake: FakeShotgun) -> dict:
    t1 = fake.add("Task", content="Comp", project=DEMO, task_assignees=[{"type": "HumanUser", "id": 42}])
    t2 = fake.add("Task", content="Light", project=DEMO, task_assignees=[{"type": "HumanUser", "id": 42}])
    t3 = fake.add("Task", content="Anim", project=DEMO, task_assignees=[{"type": "HumanUser", "id": 7}])
    for code, task, when in (
        ("comp_v001", t1, "2026-12-01"),
        ("comp_v002", t1, "2026-12-03"),
        ("light_v001", t2, "2026-12-02"),
        ("anim_v001", t3, "2026-12-02"),
    ):
        fake.add("Version", code=code, sg_task=task, created_at=when, project=DEMO)
    fake.add("Note", subject="n1", tasks=[t1], sg_status_list="opn", project=DEMO)
    fake.add("Note", subject="n2", tasks=[t1, t2], sg_status_list="opn", project=DEMO)
    return {"t1": t1, "t2": t2, "t3": t3}


def test_match_items_splits_text_and_keeps_entities() -> None:
    assert match_items("SH010, SH020\nSH030") == ["SH010", "SH020", "SH030"]
    assert match_items('["a", "b"]') == ["a", "b"]
    assert match_items({"type": "Task", "id": 1}) == [{"type": "Task", "id": 1}]
    assert match_items(None) == [] and match_items("") == []


def test_match_filter_shapes() -> None:
    entity = {"type": "Task", "id": 1, "content": "Comp", "Version": {"id": 9}}
    assert match_filter("sg_task", "in", [entity]) == ["sg_task", "in", [{"type": "Task", "id": 1}]]
    assert match_filter("code", "is", ["SH010"]) == ["code", "is", "SH010"]
    assert match_filter("updated_at", "in_last", ["1 day"]) == ["updated_at", "in_last", [1, "DAY"]]
    with pytest.raises(ValueError, match="takes one value"):
        match_filter("code", "is", ["a", "b"])


def test_attach_latest_keeps_first_row_per_item_and_counts_all() -> None:
    items = [{"type": "Task", "id": 1}, {"type": "Task", "id": 2}]
    rows = [
        {"type": "Version", "id": 11, "sg_task": {"type": "Task", "id": 1, "name": "Comp"}},
        {"type": "Version", "id": 10, "sg_task": {"type": "Task", "id": 1}},
    ]
    matched, kept = attach(items, rows, "sg_task", "Version", "latest")
    assert matched[0]["Version"]["id"] == 11 and matched[0]["Version_count"] == 2
    assert matched[1]["Version"] is None and matched[1]["Version_count"] == 0
    assert [r["id"] for r in kept] == [11]


def test_find_tasks_assigned_to_a_wired_user(tasks: dict, handle: dict) -> None:
    find = wired(
        FlowFind(name="tasks"),
        handle,
        entity_type="Task",
        fields=["content"],
        match_field="task_assignees",
        match=[{"type": "HumanUser", "id": 42, "name": "Ada"}],
    )
    variant, _ = find.execute()
    assert variant == "success"
    assert sorted(t["content"] for t in out(find, "entities")) == ["Comp", "Light"]
    sent = [c for c in find.sg().calls if c[0] == "find"][-1][1][1]
    assert ["task_assignees", "in", [{"type": "HumanUser", "id": 42}]] in sent


def test_latest_version_per_task_joined_onto_the_tasks(tasks: dict, handle: dict) -> None:
    wanted = [dict(tasks["t1"], content="Comp"), dict(tasks["t2"], content="Light")]
    find = wired(
        FlowFind(name="versions"),
        handle,
        entity_type="Version",
        fields=["code"],
        match_field="sg_task",
        match=wanted,
        one_per="latest",
    )
    variant, text = find.execute()
    assert variant == "success" and "2 of 2 matched values" in text
    assert [v["code"] for v in out(find, "entities")] == ["comp_v002", "light_v001"]
    matched = out(find, "matched")
    assert matched[0]["content"] == "Comp" and matched[0]["Version"]["code"] == "comp_v002"
    assert matched[0]["Version_count"] == 2 and matched[1]["Version"]["code"] == "light_v001"
    call = [c for c in find.sg().calls if c[0] == "find"][-1]
    assert call[2]["order"][0] == {"field_name": "created_at", "direction": "desc"}
    assert "sg_task" in call[1][2]  # the match field is fetched so results can be joined


def test_note_counts_on_a_multi_entity_field(tasks: dict, handle: dict) -> None:
    find = wired(
        FlowFind(name="notes"),
        handle,
        entity_type="Note",
        fields=["subject"],
        filters=[["sg_status_list", "is", "opn"]],
        match_field="tasks",
        match=[tasks["t1"], tasks["t2"], tasks["t3"]],
    )
    find.execute()
    counts = [m["Note_count"] for m in out(find, "matched")]
    assert counts == [2, 1, 0]


def test_empty_match_makes_no_call(tasks: dict, handle: dict) -> None:
    find = wired(FlowFind(name="v"), handle, entity_type="Version", match_field="sg_task", match=[])
    before = len(find.sg().calls)
    variant, text = find.execute()
    assert variant == "warning" and "empty" in text and len(find.sg().calls) == before
    assert out(find, "entities") == [] and out(find, "count") == 0


def test_empty_exclusion_match_excludes_nothing(fake: FakeShotgun, handle: dict) -> None:
    fake.add("Shot", code="SH010", project=DEMO)
    fake.add("Shot", code="SH020", project=DEMO)
    for operator in ("not_in", "is_not"):
        find = wired(FlowFind(name="s"), handle, entity_type="Shot", fields=["code"], match_field="code", match=[])
        find.set_parameter_value("match_operator", operator)
        variant, _ = find.execute()
        assert variant == "success", operator
        assert sorted(s["code"] for s in out(find, "entities")) == ["SH010", "SH020"], operator


def test_text_match_on_code(fake: FakeShotgun, handle: dict) -> None:
    fake.add("Shot", code="SH010", project=DEMO)
    fake.add("Shot", code="SH020", project=DEMO)
    find = wired(
        FlowFind(name="s"),
        handle,
        entity_type="Shot",
        fields=["code"],
        match_field="code",
        match_operator="is",
        match="SH020",
    )
    find.execute()
    assert [s["code"] for s in out(find, "entities")] == ["SH020"]
    assert out(find, "matched")[0]["value"] == "SH020" and out(find, "matched")[0]["Shot_count"] == 1


def test_pending_match_values_are_refused(fake: FakeShotgun, handle: dict) -> None:
    find = wired(
        FlowFind(name="v"),
        handle,
        entity_type="Version",
        match_field="sg_task",
        match=[{"type": "Task", "id": None, "pending": "Flow Create:1"}],
    )
    with pytest.raises(PendingEntityError):
        find.execute()


def test_latest_needs_a_join_operator(fake: FakeShotgun, handle: dict) -> None:
    find = wired(
        FlowFind(name="v"),
        handle,
        entity_type="Version",
        match_field="created_at",
        match_operator="greater_than",
        match="2026-12-01",
        one_per="latest",
    )
    with pytest.raises(RuntimeError, match="latest needs"):
        find.execute()


def test_schema_field_list_is_short_text(fake: FakeShotgun, handle: dict) -> None:
    text = field_table("Shot", SCHEMA["Shot"])
    assert text.splitlines()[0].startswith("Shot fields")
    assert "sg_status_list | status_list | Status | wtg, ip, fin" in text
    assert "sg_secret" not in text  # hidden fields stay out
    find = wired(FlowFind(name="schema"), handle, entity_type="Shot", mode="schema")
    find.execute()
    assert "sg_sequence | entity | Sequence | Sequence" in out(find, "field_list")


def test_two_wired_filters_find_one_task_of_one_shot(fake: FakeShotgun, handle: dict) -> None:
    shot = fake.add("Shot", code="SH010", project=DEMO)
    other = fake.add("Shot", code="SH020", project=DEMO)
    fake.add("Task", content="Comp", entity=shot, project=DEMO)
    fake.add("Task", content="Light", entity=shot, project=DEMO)
    fake.add("Task", content="Comp", entity=other, project=DEMO)
    find = wired(
        FlowFind(name="task"),
        handle,
        entity_type="Task",
        fields=["content"],
        match_field="entity",
        match_operator="is",
        match=dict(shot, code="SH010"),
        match_field_2="content",
        match_operator_2="is",
        match_2="Comp",
    )
    find.execute()
    assert [(t["content"], t["entity"]["id"]) for t in out(find, "entities")] == [("Comp", shot["id"])]


def test_any_applies_to_the_typed_filters_only(fake: FakeShotgun, handle: dict) -> None:
    from tests.fake_shotgun import OTHER

    fake.add("Shot", code="SH010", sg_status_list="ip", project=DEMO)
    fake.add("Shot", code="XX010", sg_status_list="ip", project=OTHER)
    find = wired(
        FlowFind(name="s"),
        handle,
        entity_type="Shot",
        fields=["code"],
        filters=[["sg_status_list", "is", "ip"], ["code", "is", "nope"]],
        filter_operator="any",
    )
    find.execute()
    assert [s["code"] for s in out(find, "entities")] == ["SH010"]  # never the other project's shot


def test_dates_become_utc_timestamps_on_date_time_fields() -> None:
    assert match_filter("created_at", "greater_than", ["2026-12-07"], date_time=True) == [
        "created_at",
        "greater_than",
        "2026-12-07T00:00:00Z",
    ]
    assert match_filter("created_at", "greater_than", ["2026-12-07 09:30"], date_time=True)[2] == "2026-12-07T09:30:00Z"
    assert match_filter("due_date", "greater_than", ["2026-12-07"])[2] == "2026-12-07"  # date fields take dates


def test_find_converts_a_wired_date_for_created_at(fake: FakeShotgun, handle: dict) -> None:
    find = wired(
        FlowFind(name="v"),
        handle,
        entity_type="Version",
        match_field="created_at",
        match_operator="greater_than",
        match="2026-12-07",
    )
    find.execute()
    sent = [c for c in fake.calls if c[0] == "find"][-1][1][1]
    assert ["created_at", "greater_than", "2026-12-07T00:00:00Z"] in sent


def test_fail_if_empty_stops_the_run(fake: FakeShotgun, handle: dict) -> None:
    find = wired(
        FlowFind(name="s"),
        handle,
        entity_type="Shot",
        match_field="code",
        match_operator="is",
        match="NOPE",
        fail_if_empty=True,
    )
    with pytest.raises(RuntimeError, match="No Shot matched"):
        find.execute()
    find.set_parameter_value("match", "")
    with pytest.raises(RuntimeError, match="match is empty"):
        find.execute()
    find.set_parameter_value("fail_if_empty", False)
    assert find.execute()[0] == "warning"
