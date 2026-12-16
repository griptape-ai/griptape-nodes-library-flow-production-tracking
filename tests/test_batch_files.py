"""Flow Batch and Flow Files."""

from __future__ import annotations

from pathlib import Path

import pytest
from flow_tracking import base
from flow_tracking._kit.errors import PendingEntityError, ProjectScopeError, WriteLimitError, WriteRefused
from flow_tracking.batch import FlowBatch
from flow_tracking.create import FlowCreate
from flow_tracking.files import FlowFiles
from flow_tracking.update import FlowUpdate

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, OTHER, FakeShotgun


def batch_node(handle: dict, *request_lists, **values) -> FlowBatch:
    node = wired(FlowBatch(name="Flow Batch"), handle)
    parameter = node.get_parameter_by_name("requests")
    for requests in request_lists:
        row = parameter.add_child_parameter()
        node.set_parameter_value(row.name, requests)
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def test_batch_sends_create_and_update_requests_in_one_call(fake: FakeShotgun, handle: dict) -> None:
    shot = fake.add("Shot", code="SH010", sg_status_list="ip", project=DEMO)
    create = wired(FlowCreate(name="Flow Create"), handle, entity_type="Shot", run="batch")
    create.load()
    create.set_parameter_value("code", "SH090")
    create.execute()
    update = wired(FlowUpdate(name="Flow Update"), handle, entity_type="Shot", entity=shot, run="batch")
    update.load()
    update.set_parameter_value("fields", ["sg_status_list"])
    update.set_parameter_value("sg_status_list", "fin")
    update.execute()
    node = batch_node(handle, out(create, "requests"), out(update, "requests"))
    assert node.choices_of("run") == ["dry run", "execute"]
    variant, text = node.execute()
    assert text.startswith("Dry run: sg.batch with 2 requests (1 create Shot, 1 update Shot)")
    assert fake.count("batch") == 0
    node.set_parameter_value("run", "execute")
    variant, text = node.execute()
    assert fake.count("batch") == 1 and "Executed 2 requests in one transaction" in text
    assert fake.row("Shot", shot["id"])["sg_status_list"] == "fin"
    assert [e["type"] for e in out(node, "entities")] == ["Shot", "Shot"]
    node.execute()  # same requests again: reused, not sent twice
    assert fake.count("batch") == 1


def test_batch_refuses_requests_that_need_a_pending_entity(fake: FakeShotgun, handle: dict) -> None:
    requests = [
        {"request_type": "create", "entity_type": "Shot", "data": {"code": "SH090", "project": DEMO}},
        {
            "request_type": "create",
            "entity_type": "Task",
            "data": {"content": "comp", "entity": {"type": "Shot", "id": None, "pending": "Make Shot:1"}},
        },
    ]
    node = batch_node(handle, requests)
    with pytest.raises(WriteRefused, match="request 2 \\(create Task\\) needs the Shot that Make Shot will make"):
        node.execute()
    pending_update = [
        {
            "request_type": "update",
            "entity_type": "Shot",
            "entity_id": None,
            "data": {},
            "entity": {"type": "Shot", "id": None, "pending": "Make Shot:1"},
        }
    ]
    node = batch_node(handle, pending_update)
    with pytest.raises(WriteRefused, match="Execute Make Shot first"):
        node.execute()
    assert fake.count("batch") == 0


def test_batch_checks_requests_limits_and_scope(fake: FakeShotgun, handle: dict) -> None:
    node = batch_node(handle, [{"request_type": "explode", "entity_type": "Shot"}])
    with pytest.raises(RuntimeError, match="request_type must be create, update or delete"):
        node.execute()
    many = [{"request_type": "create", "entity_type": "Shot", "data": {"code": str(i)}} for i in range(3)]
    node = batch_node(handle, many, run="execute", max_writes=2)
    with pytest.raises(WriteLimitError):
        node.execute()
    theirs = fake.add("Shot", code="XX", project=OTHER)
    node = batch_node(
        handle, [{"request_type": "delete", "entity_type": "Shot", "entity_id": theirs["id"]}], run="execute"
    )
    with pytest.raises(ProjectScopeError, match="Other"):
        node.execute()
    assert fake.count("batch") == 0


@pytest.fixture
def movie(tmp_path: Path) -> Path:
    path = tmp_path / "comp_v001.mov"
    path.write_bytes(b"movie")
    return path


def files(handle: dict, entity, **values) -> FlowFiles:
    node = wired(FlowFiles(name="Flow Files"), handle, entity=entity)
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def test_upload_dry_run_after_a_pending_note_and_execute_refuses_it(
    fake: FakeShotgun, handle: dict, tmp_path: Path
) -> None:
    frames = []
    for n in (1012, 1020):
        frame = tmp_path / f"frame_{n}.png"
        frame.write_bytes(b"png")
        frames.append(str(frame))
    note = {"type": "Note", "id": None, "pending": "Flow Create:1"}
    node = files(handle, note, file=frames, one_per_item=True)
    variant, text = node.execute()
    assert text.startswith("Dry run, after Flow Create: 2 uploads as attachments on the new Note from Flow Create")
    assert "email its addressees" in text
    assert "\n".join(node.calls).count("sg.upload(") == 2
    node.set_parameter_value("run", "execute")
    with pytest.raises(PendingEntityError, match="Not executed: entity is still a pending Note from Flow Create"):
        node.execute()
    assert fake.count("upload") == 0


def test_upload_into_a_url_field_and_reuse(fake: FakeShotgun, handle: dict, movie: Path) -> None:
    version = fake.add("Version", code="v1", project=DEMO)
    node = files(handle, version, field_name="sg_uploaded_movie", file=str(movie), run="execute")
    variant, text = node.execute()
    assert variant == "success" and "Executed 1 sg.upload to sg_uploaded_movie: comp_v001.mov" in text
    assert fake.row("Version", version["id"])["sg_uploaded_movie"]["name"] == "comp_v001.mov"
    assert out(node, "attachment")["type"] == "Attachment"
    node.execute()
    assert fake.count("upload") == 1


def test_image_field_uses_upload_thumbnail_and_keeps_the_old_image(
    fake: FakeShotgun, handle: dict, movie: Path
) -> None:
    shot = fake.add("Shot", code="SH010", image="https://fake/thumb/old.jpg", project=DEMO)
    node = files(handle, shot, field_name="image", file=str(movie))
    variant, text = node.execute()
    assert "can't be undone" in text
    node.set_parameter_value("run", "execute")
    node.execute()
    assert fake.calls[-1][0] == "upload_thumbnail"
    saved = base.OUTPUTS() / "flow_downloads" / "replaced_thumbnails" / f"Shot_{shot['id']}_old.jpg"
    assert saved.exists()


def test_note_upload_names_addressees(fake: FakeShotgun, handle: dict, movie: Path) -> None:
    note = fake.add("Note", subject="hi", addressings_to=[{"type": "HumanUser", "id": 3, "name": "ana"}], project=DEMO)
    node = files(handle, note, file=str(movie))
    variant, text = node.execute()
    assert "can make Flow Production Tracking email ana (HumanUser 3)" in text


def test_upload_scope_is_checked(fake: FakeShotgun, handle: dict, movie: Path) -> None:
    theirs = fake.add("Version", code="x", project=OTHER)
    node = files(handle, theirs, file=str(movie), run="execute")
    with pytest.raises(ProjectScopeError):
        node.execute()


def test_download_a_field_and_attachments_into_outputs(fake: FakeShotgun, handle: dict, movie: Path) -> None:
    version = fake.add("Version", code="v1", project=DEMO)
    fake.upload("Version", version["id"], str(movie), field_name="sg_uploaded_movie")
    node = files(handle, version, mode="download", field_name="sg_uploaded_movie")
    variant, text = node.execute()
    assert variant == "success" and "Saved 1 file" in text
    artifact = out(node, "file")
    assert (
        Path(artifact.value).read_bytes() == b"movie"
        and Path(artifact.value).parent == base.OUTPUTS() / "flow_downloads"
    )
    node.set_parameter_value("field_name", "(attachment)")
    variant, text = node.execute()
    assert "Saved 1 file" in text
    empty = files(handle, fake.add("Version", code="v2", project=DEMO), mode="download", field_name="sg_uploaded_movie")
    assert empty.execute()[0] == "warning"


def test_batch_refuses_site_wide_types(fake: FakeShotgun, handle: dict) -> None:
    user = fake.add("HumanUser", name="ana")
    for request in (
        {"request_type": "update", "entity_type": "HumanUser", "entity_id": user["id"], "data": {"name": "bo"}},
        {"request_type": "delete", "entity_type": "Step", "entity_id": fake.add("Step", code="comp")["id"]},
        {"request_type": "create", "entity_type": "Department", "data": {"name": "fx"}},
        {"request_type": "delete", "entity_type": "Project", "entity_id": 99},
    ):
        node = batch_node(handle, [request])
        variant, text = node.execute()
        assert "would be refused: Refused:" in text and "site-wide" in text
        node.set_parameter_value("run", "execute")
        with pytest.raises(ProjectScopeError, match="site-wide"):
            node.execute()
    assert fake.count("batch") == 0
    own = batch_node(
        handle, [{"request_type": "update", "entity_type": "Project", "entity_id": 101, "data": {"name": "D"}}]
    )
    own.set_parameter_value("run", "execute")
    variant, _ = own.execute()
    assert variant == "success" and fake.count("batch") == 1


def test_upload_to_a_site_wide_record_is_refused(fake: FakeShotgun, handle: dict, movie: Path) -> None:
    user = fake.add("HumanUser", name="ana")
    node = files(handle, user, field_name="image", file=str(movie), run="execute")
    with pytest.raises(ProjectScopeError, match="HumanUser records are site-wide"):
        node.execute()
    assert fake.count("upload_thumbnail") == 0
