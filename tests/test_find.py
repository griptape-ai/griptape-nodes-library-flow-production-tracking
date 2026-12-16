"""Flow Find: find, find_one, schema mode, filter checks, the FilterBuilder's ui_options."""

from __future__ import annotations

import pytest
from flow_tracking import schema
from flow_tracking._kit.errors import FilterError, PendingEntityError
from flow_tracking.find import FlowFind, parse_order

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, OTHER, FakeShotgun


@pytest.fixture
def shots(fake: FakeShotgun) -> FakeShotgun:
    fake.add("Shot", code="SH010", sg_status_list="ip", sg_cut_in=1001, project=DEMO)
    fake.add("Shot", code="SH020", sg_status_list="fin", sg_cut_in=1050, project=DEMO)
    fake.add("Shot", code="XX010", sg_status_list="ip", project=OTHER)
    return fake


def test_not_loaded_says_so_and_checks_only_shape(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code"])
    assert "not loaded" in find.loaded_text()
    find.set_parameter_value("filters", [["sg_status_list", "is", "ip"]])
    variant, text = find.execute()
    assert variant == "success" and "not loaded" in text
    assert [e["code"] for e in out(find, "entities")] == ["SH010"]  # project scoped: XX010 is in Other


def test_load_fills_fields_and_the_widget(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot")
    for name in ("fields", "order", "field"):
        find.get_parameter_by_name(name).get_changes().clear()
    text = find.load()
    assert "Loaded Shot" in text
    assert "sg_status_list" in find.choices_of("fields")
    # What the editor receives, not just the trait's state: the multi-select and dropdowns must be re-sent.
    sent = find.get_parameter_by_name("fields").get_changes()["ui_options"]["multi_options"]["choices"]
    assert "sg_status_list" in sent
    assert "sg_status_list" in find.get_parameter_by_name("field").get_changes()["ui_options"]["simple_dropdown"]
    assert "created_at desc" in find.choices_of("order")
    options = find.get_parameter_by_name("filters").ui_options
    assert (
        options["format"] == "shotgrid"
        and options["widget"] == "FilterBuilder"
        and options["library"] == "Flow Production Tracking Library"
    )
    codes = {f["code"]: f for f in options["fields"]}
    assert codes["sg_status_list"]["values"] == ["wtg", "ip", "fin"]
    assert options["operators"]["status_list"] == schema.OPERATORS["status_list"]
    assert options["operators"]["*"] == schema.OPERATORS["*"]
    assert "Shot · 11 fields" in options["loaded"]
    assert find.get_parameter_value("fields")[0] == "code"  # the type's defaults once loaded


def test_find_sends_exactly_the_filters_fields_order_and_limit(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot")
    find.load()
    find.set_parameter_value("filters", [["sg_cut_in", "greater_than", 1000]])
    find.set_parameter_value("fields", ["code", "sg_cut_in"])
    find.get_parameter_by_name("order").add_child_parameter()
    row = find.get_parameter_by_name("order").get_child_parameters()[0]
    find.set_parameter_value(row.name, "sg_cut_in desc")
    find.set_parameter_value("limit", 1)
    find.execute()
    method, args, kwargs = shots.calls[-1]
    assert method == "find"
    assert args == (
        "Shot",
        [["sg_cut_in", "greater_than", 1000], ["project", "is", {"type": "Project", "id": 101}]],
        ["code", "sg_cut_in"],
    )
    assert kwargs["order"] == [{"field_name": "sg_cut_in", "direction": "desc"}] and kwargs["limit"] == 1
    assert out(find, "count") == 1 and out(find, "entity")["code"] == "SH020"
    assert "\n".join(find.calls).startswith('sg.find("Shot"')


def test_first_only_uses_find_one_and_any_matches_either(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", first_only=True, project_only=False)
    find.set_parameter_value("filters", [["code", "is", "SH020"], ["code", "is", "XX010"]])
    find.set_parameter_value("filter_operator", "any")
    find.execute()
    assert shots.calls[-1][0] == "find_one"
    assert out(find, "count") == 1


def test_bad_filters_are_refused_before_the_call(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot")
    find.load()
    calls = len(shots.calls)
    find.set_parameter_value("filters", [["sg_status_list", "contains", "i"]])
    with pytest.raises(FilterError, match="contains doesn't fit sg_status_list"):
        find.execute()
    find.set_parameter_value("filters", [["nope", "is", 1]])
    with pytest.raises(FilterError, match="isn't a field"):
        find.execute()
    find.set_parameter_value("filters", '[["created_at", "in_last", [7, "DAYS"]]]')  # wired text, bad unit
    with pytest.raises(FilterError, match="unit"):
        find.execute()
    assert len(shots.calls) == calls
    find.set_parameter_value("filters", [["sg_sequence.Sequence.code", "is", "SEQ010"]])  # dot paths are fine
    find.execute()


def test_pending_entities_in_filters_are_refused(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Version")
    pending = {"type": "Shot", "id": None, "pending": "Flow Create:1"}
    find.set_parameter_value("filters", [["entity", "is", pending]])
    with pytest.raises(PendingEntityError, match="Flow Create"):
        find.execute()


def test_retired_only(shots: FakeShotgun, handle: dict) -> None:
    shots.retired.add(("Shot", 5000))
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", retired_only=True)
    find.execute()
    assert [e["id"] for e in out(find, "entities")] == [5000]


def test_schema_mode_one_field_and_whole_type(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", mode="schema", field="sg_status_list")
    variant, text = find.execute()
    assert text == "sg_status_list on Shot: status_list, 3 values."
    assert set(out(find, "schema")) == {"sg_status_list"}
    find.set_parameter_value("field", "")
    variant, text = find.execute()
    assert "11 fields" in text and schema.cached_fields("studio.shotgrid.test", 101, "Shot")[0] is not None


def test_mode_hides_rows_and_session_wire_is_required(fake: FakeShotgun) -> None:
    find = FlowFind(name="find")
    find.set_parameter_value("mode", "schema")
    assert find.get_parameter_by_name("filters").ui_options.get("hide") is True
    assert find.get_parameter_by_name("field").ui_options.get("hide") is False
    with pytest.raises(RuntimeError, match="Wire a Flow Session"):
        find.execute()


def test_fields_follow_the_type_until_someone_picks(fake: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Task")
    assert find.get_parameter_value("fields") == ["content"]
    find.set_parameter_value("fields", ["content", "entity"])
    find.set_parameter_value("entity_type", "Shot")
    assert find.get_parameter_value("fields") == ["content", "entity"]


def test_parse_order() -> None:
    assert parse_order(["code", "created_at desc", ""]) == [
        {"field_name": "code", "direction": "asc"},
        {"field_name": "created_at", "direction": "desc"},
    ]


def test_layout_follows_the_shared_spec(fake: FakeShotgun, handle: dict) -> None:
    find = FlowFind(name="find")
    names = [p.name for p in find.parameters]
    order = ["sg", "mode", "entity_type", "filters", "filter_operator", "project_only", "match", "match_field"]
    order += ["match_operator", "fields", "order", "one_per", "limit", "offset", "first_only", "fail_if_empty"]
    order += ["retired_only", "entities", "entity", "count", "matched", "schema", "field_list"]
    assert [n for n in names if n in order] == order
    assert find.get_parameter_by_name("match_2").parent_element_name == "More matching"
    assert find.get_parameter_by_name("calls") is None


def test_offset_pages_or_skips(shots: FakeShotgun, handle: dict) -> None:
    shots.add("Shot", code="SH030", project=DEMO)
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code"])
    find.get_parameter_by_name("order").add_child_parameter()
    find.set_parameter_value(find.get_parameter_by_name("order").get_child_parameters()[0].name, "code asc")
    find.set_parameter_value("limit", 1)
    find.set_parameter_value("offset", 1)
    find.execute()
    assert [s["code"] for s in out(find, "entities")] == ["SH020"]
    assert [c for c in shots.calls if c[0] == "find"][-1][2]["page"] == 2
    find.set_parameter_value("limit", 2)
    find.execute()  # 1 isn't a multiple of 2: fetch 3, skip 1
    assert [s["code"] for s in out(find, "entities")] == ["SH020", "SH030"]


def test_offset_past_the_server_page_size_skips_instead_of_paging(shots: FakeShotgun, handle: dict) -> None:
    # sg.find takes limit as the page size only up to records_per_page; above it, page counts server-size pages.
    shots.config.records_per_page = 2
    for code in ("SH030", "SH040", "SH050", "SH060"):
        shots.add("Shot", code=code, project=DEMO)
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code"])
    find.get_parameter_by_name("order").add_child_parameter()
    find.set_parameter_value(find.get_parameter_by_name("order").get_child_parameters()[0].name, "code asc")
    find.set_parameter_value("limit", 3)
    find.set_parameter_value("offset", 3)
    find.execute()
    assert [s["code"] for s in out(find, "entities")] == ["SH040", "SH050", "SH060"]
    assert [c for c in shots.calls if c[0] == "find"][-1][2]["page"] is None
    find.set_parameter_value("limit", 2)
    find.set_parameter_value("offset", 2)
    find.execute()  # within the page size: still one page
    assert [s["code"] for s in out(find, "entities")] == ["SH030", "SH040"]
    assert [c for c in shots.calls if c[0] == "find"][-1][2]["page"] == 2


def test_typed_empty_in_and_not_in(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code"])
    find.load()
    find.set_parameter_value("filters", [["sg_status_list", "in", []]])
    find.execute()
    assert out(find, "entities") == []
    find.set_parameter_value("filters", [["sg_status_list", "not_in", []]])
    find.execute()
    assert [s["code"] for s in out(find, "entities")] == ["SH010", "SH020"]
    sent = [c for c in shots.calls if c[0] == "find"][-1][1][1]
    assert all(f[2] for f in sent if isinstance(f, list) and f[1] in ("in", "not_in"))


def test_status_panel_shows_the_outcome_and_the_call(shots: FakeShotgun, handle: dict) -> None:
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code"])
    find.run_node()
    lines = find.status_text().splitlines()
    assert lines[0].startswith("2 Shot records.") and lines[2].startswith('sg.find("Shot"')


def test_datetimes_come_out_as_iso_text(fake: FakeShotgun, handle: dict) -> None:
    from datetime import UTC, datetime, timedelta, timezone

    fake.add(
        "Shot",
        code="SH1",
        created_at=datetime(2026, 8, 1, 5, 0, tzinfo=timezone(timedelta(hours=-7))),
        project=DEMO,
    )
    find = wired(FlowFind(name="find"), handle, entity_type="Shot", fields=["code", "created_at"])
    find.execute()
    assert out(find, "entities")[0]["created_at"] == "2026-08-01T12:00:00Z"
    assert datetime.fromisoformat(out(find, "entity")["created_at"].replace("Z", "+00:00")).tzinfo == UTC
