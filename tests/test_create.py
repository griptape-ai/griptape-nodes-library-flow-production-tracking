"""Flow Create: dry run, execute, batch, and every write rule."""

from __future__ import annotations

import json

import pytest
from flow_tracking import base
from flow_tracking._kit.errors import FanOutError, PendingEntityError, ProjectScopeError, RunLimitError, WriteLimitError
from flow_tracking._kit.record import RECORD_DIR
from flow_tracking.create import FlowCreate
from flow_tracking.session import FlowSession

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, OTHER, FakeShotgun


def create(handle: dict, entity_type: str = "Shot", **values) -> FlowCreate:
    node = wired(FlowCreate(name="Flow Create"), handle, entity_type=entity_type)
    node.load()
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def test_create_starts_on_dry_run_with_the_required_fields(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle)
    assert node.get_parameter_value("run") == "dry run"
    assert node.choices_of("run") == ["dry run", "execute", "batch"]
    assert node.get_parameter_value("fields") == ["code"]
    assert node.get_parameter_by_name("code") is not None
    node.set_parameter_value("fields", [])  # required fields can't be unpicked
    assert node.get_parameter_by_name("code") is not None
    names = [c.name for c in node.root_ui_element._children]  # noqa: SLF001
    assert names.index("values") == names.index("fields") + 1


def test_dry_run_writes_nothing_and_outputs_pending_entities(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, fields=["code", "sg_status_list"], code="SH090", sg_status_list="wtg")
    variant, text = node.execute()
    assert variant == "warning"
    assert text.startswith("Dry run: 1 sg.create call on Shot in Demo. Nothing written.")
    assert fake.count("create") == 0
    assert out(node, "entity") == {
        "type": "Shot",
        "id": None,
        "pending": "Flow Create:1",
        "name": "SH090",
        "code": "SH090",
        "sg_status_list": "wtg",  # what the record will have, for previews downstream
    }
    calls = "\n".join(node.calls)
    assert '"project": {"type": "Project", "id": 101}' in calls and '"sg_status_list": "wtg"' in calls


def test_execute_creates_records_and_writes_the_change_record(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, fields=["code", "sg_cut_in"], code="SH090", sg_cut_in=1001, run="execute")
    node.set_parameter_value("return_fields", ["code"])
    variant, text = node.execute()
    assert variant == "success" and "Executed 1 sg.create on Shot in Demo" in text
    entity = out(node, "entity")
    assert entity["type"] == "Shot" and entity["code"] == "SH090"
    assert fake.row("Shot", entity["id"])["project"] == {"type": "Project", "id": 101}
    method, args, _ = [c for c in fake.calls if c[0] == "create"][0]
    assert args == ("Shot", {"code": "SH090", "sg_cut_in": 1001, "project": {"type": "Project", "id": 101}}, ["code"])
    records = list((base.OUTPUTS() / RECORD_DIR).glob("*.jsonl"))
    lines = [json.loads(line) for line in records[0].read_text().splitlines()]
    assert [line["status"] for line in lines] == ["planned", "done"]
    assert lines[1]["ids"] == [{"type": "Shot", "id": entity["id"]}] and lines[0]["call"] == "sg.create"


def test_running_again_reuses_what_it_made_unless_write_again(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, code="SH090", run="execute")
    node.execute()
    first = out(node, "entity")["id"]
    variant, text = node.execute()
    assert fake.count("create") == 1
    assert text.startswith(f"Already made Shot {first}") and out(node, "entity")["id"] == first
    node.set_parameter_value("write_again", True)
    node.execute()
    assert fake.count("create") == 2 and out(node, "entity")["id"] != first


def test_a_list_into_a_single_field_is_an_error_not_a_fan_out(fake: FakeShotgun, handle: dict) -> None:
    shots = [fake.add("Shot", code=f"SH{i}", project=DEMO) for i in range(3)]
    node = create(handle, "Version", fields=["code", "entity"], code="test")
    node.set_parameter_value("entity__value", shots)
    with pytest.raises(FanOutError, match='list of 3. Turn on "one per item"'):
        node.execute()
    assert fake.count("create") == 0


def test_one_per_item_makes_one_record_per_item(fake: FakeShotgun, handle: dict) -> None:
    shots = [fake.add("Shot", code=f"SH{i}", project=DEMO) for i in range(3)]
    node = create(handle, "Version", fields=["code", "entity"], one_per_item=True, run="execute")
    node.set_parameter_value("code", ["v1", "v2", "v3"])
    node.set_parameter_value("entity__value", shots)
    variant, text = node.execute()
    assert fake.count("create") == 3
    made = [fake.row("Version", e["id"]) for e in out(node, "entities")]
    assert [v["entity"]["id"] for v in made] == [s["id"] for s in shots]
    assert [v["code"] for v in made] == ["v1", "v2", "v3"]


def test_a_list_wired_into_a_text_field_is_still_a_fan_out(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle)
    node.set_parameter_value("code", ["a", "b"])  # the text input stores it as JSON text
    with pytest.raises(FanOutError, match="code takes one value but got a list of 2"):
        node.execute()


def test_max_writes_and_the_run_total_stop_before_writing(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, one_per_item=True, run="execute", max_writes=2)
    node.set_parameter_value("code", ["a", "b", "c"])
    with pytest.raises(WriteLimitError, match="3 sg.create calls is over max writes \\(2\\)"):
        node.execute()
    node.set_parameter_value("run", "dry run")
    variant, text = node.execute()
    assert "execute would stop: 3 creates is over max writes (2)." in text
    session = FlowSession(name="small")
    session.set_parameter_value("project", "Demo")
    session.set_parameter_value("run_limit", 2)
    session.execute()
    node.set_parameter_value("sg", session.parameter_output_values["sg"])
    node.set_parameter_value("run", "execute")
    node.set_parameter_value("max_writes", 10)
    with pytest.raises(RunLimitError, match="2 of its 2 left"):
        node.execute()
    assert fake.count("create") == 0


def test_project_scope_is_enforced(fake: FakeShotgun, handle: dict, secrets: dict) -> None:
    node = create(handle, fields=["code", "project"], code="x", project=OTHER, run="execute")
    with pytest.raises(ProjectScopeError, match="Other isn't one of this session's writable projects"):
        node.execute()
    node.set_parameter_value("run", "dry run")
    variant, text = node.execute()
    assert "execute would be refused" in text
    node.set_parameter_value("fields", ["code"])
    secrets["SHOTGRID_WRITE_PROJECTS"] = "Somewhere Else"
    node.set_parameter_value("run", "execute")
    with pytest.raises(ProjectScopeError, match="SHOTGRID_WRITE_PROJECTS only allows writes to Somewhere Else"):
        node.execute()
    assert fake.count("create") == 0


def test_execute_refuses_a_pending_entity(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, "Version", fields=["code", "entity"], code="v1", run="execute")
    node.set_parameter_value("entity__value", {"type": "Shot", "id": None, "pending": "Make Shot:1"})
    with pytest.raises(PendingEntityError, match="Set Make Shot to execute and run it first"):
        node.execute()


def test_batch_outputs_requests_and_pending_entities(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, code="SH090", run="batch")
    variant, text = node.execute()
    assert text.startswith("Batch: 1 create request on Shot for Flow Batch")
    assert out(node, "requests") == [
        {
            "request_type": "create",
            "entity_type": "Shot",
            "data": {"code": "SH090", "project": {"type": "Project", "id": 101}},
            "return_fields": None,
        }
    ]
    assert out(node, "entity")["pending"] == "Flow Create:1"
    assert fake.count("create") == 0


def test_note_dry_run_names_who_gets_emailed(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, "Note", fields=["subject", "addressings_to"], subject="Comp notes")
    node.set_parameter_value("addressings_to", [{"type": "HumanUser", "id": 7, "name": "ana"}])
    variant, text = node.execute()
    assert "Flow Production Tracking will email ana (HumanUser 7)." in text


def test_changing_the_type_rebuilds_values_and_parks_typed_ones(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, fields=["code", "description"], code="SH090", description="hello")
    node.set_parameter_value("entity_type", "Version")
    node.load()
    assert node.get_parameter_value("fields") == ["code"]
    assert node.get_parameter_by_name("description") is None
    node.set_parameter_value("fields", ["code", "description"])
    assert node.get_parameter_value("description") == "hello"  # parked, then restored


# ---- if_exists = reuse, and numbers from text ------------------------------------------------------------------------


def test_reuse_outputs_the_existing_record_and_creates_only_the_rest(fake: FakeShotgun, handle: dict) -> None:
    seq = fake.add("Sequence", code="GTN010", project=DEMO)
    fake.add("Shot", code="GTN010_0010", sg_sequence=seq, project=DEMO)
    fake.add("Shot", code="GTN010_0020", project=DEMO)  # same name, no sequence: not a match
    node = create(
        handle,
        fields=["code", "sg_sequence"],
        code=["GTN010_0010", "GTN010_0020"],
        sg_sequence=seq,
        one_per_item=True,
        if_exists="reuse",
    )
    variant, text = node.execute()
    assert "Dry run: 1 sg.create call" in text and "Reuses 1 existing Shot: GTN010_0010" in text
    entities = out(node, "entities")
    assert entities[0]["id"] is not None and entities[0]["name"] == "GTN010_0010"
    assert entities[1]["pending"] == "Flow Create:1" and entities[1]["name"] == "GTN010_0020"
    node.set_parameter_value("run", "execute")
    node.execute()
    assert fake.count("create") == 1
    assert [e["id"] is not None for e in out(node, "entities")] == [True, True]


def test_reuse_with_everything_there_writes_nothing(fake: FakeShotgun, handle: dict) -> None:
    fake.add("Sequence", code="GTN010", project=DEMO)
    node = create(handle, entity_type="Sequence", code="GTN010", if_exists="reuse", run="execute")
    variant, text = node.execute()
    assert variant == "success" and text.startswith("Nothing to create on Sequence. Reuses 1 existing")
    assert fake.count("create") == 0 and out(node, "entity")["name"] == "GTN010"


def test_reuse_is_off_by_default(fake: FakeShotgun, handle: dict) -> None:
    fake.add("Sequence", code="GTN010", project=DEMO)
    node = create(handle, entity_type="Sequence", code="GTN010")
    assert node.get_parameter_value("if_exists") == "create"
    _, text = node.execute()
    assert "Dry run: 1 sg.create call" in text and fake.count("find") == 0


def test_numbers_from_text_are_sent_as_numbers(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, fields=["code", "sg_cut_in"], code="SH090", sg_cut_in="1001", run="execute")
    node.execute()
    args = [c for c in fake.calls if c[0] == "create"][0][1]
    assert args[1]["sg_cut_in"] == 1001


def test_a_run_loads_the_schema_when_nobody_pressed_load(fake: FakeShotgun, handle: dict) -> None:
    node = wired(FlowCreate(name="Flow Create"), handle, entity_type="Shot")
    node.set_parameter_value("fields", ["code", "sg_cut_in"])  # not loaded: JSON inputs
    node.set_parameter_value("code", "SH090")
    node.set_parameter_value("sg_cut_in", "1001")
    node.set_parameter_value("run", "execute")
    node.execute()
    assert fake.count("schema_field_read") == 1
    args = [c for c in fake.calls if c[0] == "create"][0][1]
    assert args[1]["sg_cut_in"] == 1001


def test_text_survives_in_fields_that_are_not_loaded(fake: FakeShotgun, handle: dict) -> None:
    node = wired(FlowCreate(name="Flow Create"), handle, entity_type="Version")
    node.set_parameter_value("fields", ["code", "sg_status_list"])
    node.set_parameter_value("sg_status_list", "rev")  # kit 0.1.3: unloaded fields keep typed text
    node.set_parameter_value("code", "GTN010_0010_comp_v003")
    assert node.get_parameter_value("sg_status_list") == "rev"
    assert node.get_parameter_value("code") == "GTN010_0010_comp_v003"
    node.set_parameter_value("run", "execute")
    node.execute()
    args = [c for c in fake.calls if c[0] == "create"][0][1]
    assert args[1]["sg_status_list"] == "rev" and args[1]["code"] == "GTN010_0010_comp_v003"


@pytest.mark.parametrize("entity_type", ["HumanUser", "Step"])
def test_site_wide_types_are_refused(fake: FakeShotgun, handle: dict, entity_type: str) -> None:
    node = create(handle, entity_type)
    node.set_parameter_value("fields", ["name"])
    node.set_parameter_value("name", "someone")
    variant, text = node.execute()
    assert "would be refused: Refused:" in text and "site-wide" in text
    node.set_parameter_value("run", "execute")
    with pytest.raises(ProjectScopeError, match="site-wide, outside the session's project"):
        node.execute()
    assert fake.count("create") == 0


def test_creating_a_project_is_refused(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, "Project", run="execute")
    node.set_parameter_value("fields", ["name"])
    node.set_parameter_value("name", "New Show")
    with pytest.raises(ProjectScopeError, match="a new Project isn't this session's project .* site-wide"):
        node.execute()
    assert fake.count("create") == 0
