"""Flow Update: update, retire, revive; old values in one find; scope, pending and batch."""

from __future__ import annotations

import pytest
from flow_tracking._kit.errors import FanOutError, PendingEntityError, ProjectScopeError, WriteLimitError
from flow_tracking.update import FlowUpdate

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, OTHER, FakeShotgun


@pytest.fixture
def shot(fake: FakeShotgun) -> dict:
    assets = [fake.add("Asset", code=f"a{i}", project=DEMO) for i in range(3)]
    return fake.add(
        "Shot",
        code="SH010",
        sg_status_list="ip",
        sg_cut_in=1001,
        assets=[{**a, "name": f"a{i}"} for i, a in enumerate(assets)],
        project=DEMO,
    )


def update(handle: dict, entity, **values) -> FlowUpdate:
    node = wired(FlowUpdate(name="Flow Update"), handle, entity_type="Shot")
    node.load()
    node.set_parameter_value("entity", entity)
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def test_dry_run_reads_old_values_in_one_find_and_shows_old_to_new(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    node = update(handle, shot, fields=["sg_status_list", "sg_cut_in"], sg_status_list="fin", sg_cut_in=1002)
    before = fake.count("find")
    variant, text = node.execute()
    assert fake.count("find") == before + 1
    assert text.startswith("Dry run: 1 update on SH010 (Shot 5003).")
    assert 'sg_status_list "ip" -> "fin"' in text and "sg_cut_in 1001 -> 1002" in text
    assert fake.count("update") == 0
    assert out(node, "old_values")[0]["sg_status_list"] == "ip"


def test_execute_updates_and_records_the_old_values(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    node = update(handle, shot, fields=["sg_status_list"], sg_status_list="fin", run="execute")
    variant, text = node.execute()
    assert variant == "success" and "Executed 1 sg.update on Shot" in text
    assert fake.row("Shot", shot["id"])["sg_status_list"] == "fin"
    record = text.split("Change record: ")[1].rstrip(".")
    import json
    from pathlib import Path

    lines = [json.loads(line) for line in Path(record).read_text().splitlines()]
    assert lines[0]["old"] == {"sg_status_list": "ip"} and lines[1]["status"] == "done"
    assert out(node, "entity")["id"] == shot["id"]


def test_set_on_a_multi_entity_field_says_what_it_removes(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    keep = fake.row("Shot", shot["id"])["assets"][0]
    node = update(handle, shot, fields=["assets"])
    node.set_parameter_value("assets", [keep])
    node.set_parameter_value("assets__mode", "set")
    variant, text = node.execute()
    assert "set on assets removes 2 links (a1 (Asset 5001), a2 (Asset 5002)) and adds 1" in text
    node.set_parameter_value("run", "execute")
    node.execute()
    _, args, kwargs = [c for c in fake.calls if c[0] == "update"][0]
    assert kwargs["multi_entity_update_modes"] == {"assets": "set"}
    assert len(fake.row("Shot", shot["id"])["assets"]) == 1


def test_retire_and_revive(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    node = update(handle, shot, mode="retire")
    assert node.get_parameter_by_name("fields") is None
    variant, text = node.execute()
    assert text.startswith("Dry run: retire 1 Shot. They can be revived from the site's trash.")
    node.set_parameter_value("run", "execute")
    node.execute()
    assert ("Shot", shot["id"]) in fake.retired
    node.set_parameter_value("mode", "revive")
    node.set_parameter_value("run", "execute")
    variant, text = node.execute()
    assert text.startswith("Revived 1 Shot") and ("Shot", shot["id"]) not in fake.retired
    assert fake.calls[-1][0] == "revive"


def test_revive_offers_no_batch(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    node = update(handle, shot, run="batch")
    node.set_parameter_value("mode", "revive")
    assert node.choices_of("run") == ["dry run", "execute"]
    assert node.get_parameter_value("run") == "dry run"


def test_batch_mode_outputs_update_and_delete_requests(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    node = update(handle, shot, fields=["sg_status_list"], sg_status_list="fin", run="batch")
    node.execute()
    assert out(node, "requests") == [
        {"request_type": "update", "entity_type": "Shot", "entity_id": shot["id"], "data": {"sg_status_list": "fin"}}
    ]
    node.set_parameter_value("mode", "retire")
    node.set_parameter_value("run", "batch")
    node.execute()
    assert out(node, "requests") == [{"request_type": "delete", "entity_type": "Shot", "entity_id": shot["id"]}]
    assert fake.count("update") == 0 and fake.count("delete") == 0


def test_several_records_need_one_per_item(fake: FakeShotgun, handle: dict, shot: dict) -> None:
    other = fake.add("Shot", code="SH020", project=DEMO)
    node = update(handle, [shot, other], fields=["sg_status_list"], sg_status_list="fin")
    with pytest.raises(FanOutError):
        node.execute()
    node.set_parameter_value("one_per_item", True)
    before = fake.count("find")
    variant, text = node.execute()
    assert fake.count("find") == before + 1  # still one read for both
    assert "2 updates" in text


def test_records_in_other_projects_are_refused(fake: FakeShotgun, handle: dict) -> None:
    theirs = fake.add("Shot", code="XX", sg_status_list="ip", project=OTHER)
    node = update(handle, theirs, fields=["sg_status_list"], sg_status_list="fin", run="execute")
    with pytest.raises(ProjectScopeError, match="Other"):
        node.execute()
    assert fake.count("update") == 0


def test_pending_entity_dry_runs_after_its_node_and_refuses_execute(fake: FakeShotgun, handle: dict) -> None:
    pending = {"type": "Shot", "id": None, "pending": "Flow Create:1", "name": "SH090"}
    node = update(handle, pending, fields=["sg_status_list"], sg_status_list="fin")
    variant, text = node.execute()
    assert text.startswith("Dry run, after Flow Create: 1 update on the new Shot SH090 from Flow Create.")
    node.set_parameter_value("run", "execute")
    with pytest.raises(PendingEntityError, match="Flow Create"):
        node.execute()


def test_type_mismatch_and_missing_records(fake: FakeShotgun, handle: dict) -> None:
    node = update(handle, {"type": "Version", "id": 1}, fields=["sg_status_list"], sg_status_list="fin")
    with pytest.raises(RuntimeError, match="entity is Version but entity_type is Shot"):
        node.execute()
    node.set_parameter_value("entity", "Shot:4242")
    with pytest.raises(RuntimeError, match="No Shot 4242"):
        node.execute()


def test_playlist_versions_keep_the_order_they_were_wired_in(fake: FakeShotgun, handle: dict) -> None:
    v1, v2, v3 = (fake.add("Version", code=f"v00{n}", project=DEMO) for n in (1, 2, 3))
    old = fake.add("Version", code="old", project=DEMO)
    playlist = fake.add("Playlist", code="dailies", versions=[], project=DEMO)
    fake.update("Playlist", playlist["id"], {"versions": [old]})
    conn_old = next(iter(fake.records["PlaylistVersionConnection"].values()))
    conn_old["sg_sort_order"] = 1
    fake.calls.clear()
    node = wired(FlowUpdate(name="add"), handle, entity_type="Playlist")
    node.load()
    node.set_parameter_value("entity", playlist)
    node.set_parameter_value("fields", ["versions"])
    node.set_parameter_value("versions", [v3, v1, v2])
    variant, text = node.execute()
    assert "sets sg_sort_order" in "\n".join(node.calls) and f"plays in this order: Version {v3['id']}," in "\n".join(
        node.calls
    )
    assert fake.count("batch") == 0
    node.set_parameter_value("run", "execute")
    variant, text = node.execute()
    assert variant == "success", text
    order = {c["version"]["id"]: c["sg_sort_order"] for c in fake.records["PlaylistVersionConnection"].values()}
    assert order == {old["id"]: 1, v3["id"]: 2, v1["id"]: 3, v2["id"]: 4}
    assert [c[0] for c in fake.calls if c[0] in ("update", "batch")] == ["update", "batch"]


def test_playlist_order_counts_against_max_writes(fake: FakeShotgun, handle: dict) -> None:
    versions = [fake.add("Version", code=f"v{n}", project=DEMO) for n in range(4)]
    playlist = fake.add("Playlist", code="dailies", versions=[], project=DEMO)
    node = wired(FlowUpdate(name="add"), handle, entity_type="Playlist")
    node.load()
    node.set_parameter_value("entity", playlist)
    node.set_parameter_value("fields", ["versions"])
    node.set_parameter_value("versions", versions)
    node.set_parameter_value("run", "execute")
    node.set_parameter_value("max_writes", 4)  # 1 update + 4 sort orders = 5
    with pytest.raises(WriteLimitError):
        node.execute()


def test_site_wide_records_are_refused_except_the_sessions_own_project(fake: FakeShotgun, handle: dict) -> None:
    node = wired(FlowUpdate(name="Flow Update"), handle, entity_type="Project", mode="retire")
    node.set_parameter_value("entity", "Project:99")
    variant, text = node.execute()
    assert "would be refused: Refused: Project 99 isn't this session's project (Demo)" in text
    assert "site-wide" in text
    node.set_parameter_value("run", "execute")
    with pytest.raises(ProjectScopeError, match="Project records are site-wide"):
        node.execute()
    assert fake.count("delete") == 0
    own = wired(FlowUpdate(name="Flow Update 2"), handle, entity_type="Project", mode="retire", run="execute")
    own.set_parameter_value("entity", "Project:101")
    variant, text = own.execute()
    assert variant == "success" and fake.count("delete") == 1


def test_records_with_no_project_field_are_refused(fake: FakeShotgun, handle: dict) -> None:
    user = fake.add("HumanUser", name="ana")
    node = wired(FlowUpdate(name="Flow Update"), handle, entity_type="HumanUser", mode="retire", run="execute")
    node.set_parameter_value("entity", user)
    with pytest.raises(ProjectScopeError, match="HumanUser records are site-wide, outside the session's project"):
        node.execute()
    assert fake.count("delete") == 0
