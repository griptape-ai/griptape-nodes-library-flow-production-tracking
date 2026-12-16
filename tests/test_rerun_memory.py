"""Re-run memory edge cases: fetched files, site and project changes, partial failures, reused outputs."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from flow_tracking._kit.errors import RerunError
from flow_tracking._kit.session import REGISTRY
from flow_tracking.create import FlowCreate
from flow_tracking.files import FlowFiles
from flow_tracking.session import FlowSession
from flow_tracking.update import FlowUpdate

from tests.conftest import out, wired
from tests.fake_shotgun import DEMO, FakeShotgun


class BytesArtifact:
    """What an upstream node wires in when the file only exists in memory."""

    def __init__(self, value: bytes, name: str) -> None:
        self.value = value
        self.name = name


def create(handle: dict, **values: Any) -> FlowCreate:
    node = wired(FlowCreate(name="Flow Create"), handle, entity_type="Shot")
    node.load()
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def playlist_update(fake: FakeShotgun, handle: dict, versions: int, **values: Any) -> FlowUpdate:
    wanted = [fake.add("Version", code=f"v{n}", project=DEMO) for n in range(versions)]
    playlist = fake.add("Playlist", code="dailies", versions=[], project=DEMO)
    node = wired(FlowUpdate(name="add"), handle, entity_type="Playlist")
    node.load()
    node.set_parameter_value("entity", playlist)
    node.set_parameter_value("fields", ["versions"])
    node.set_parameter_value("versions", wanted)
    for name, value in values.items():
        node.set_parameter_value(name, value)
    return node


def test_bytes_upload_is_not_written_again_on_a_rerun(fake: FakeShotgun, handle: dict) -> None:
    version = fake.add("Version", code="v1", project=DEMO)
    node = wired(FlowFiles(name="Flow Files"), handle, entity=version, run="execute")
    node.set_parameter_value("file", BytesArtifact(b"frame", "frame.png"))
    node.execute()
    variant, text = node.execute()  # local_path writes a fresh temp copy each run
    assert fake.count("upload") == 1
    assert text.startswith("Already made")
    node.set_parameter_value("file", BytesArtifact(b"other frame", "frame.png"))
    node.execute()
    assert fake.count("upload") == 2


def test_a_local_file_rewritten_at_the_same_path_uploads_again(fake: FakeShotgun, handle: dict, tmp_path: Path) -> None:
    version = fake.add("Version", code="v1", project=DEMO)
    movie = tmp_path / "comp.mov"
    movie.write_bytes(b"first render")
    node = wired(FlowFiles(name="Flow Files"), handle, entity=version, run="execute")
    node.set_parameter_value("file", str(movie))
    node.execute()
    variant, text = node.execute()
    assert fake.count("upload") == 1
    assert text.startswith("Already made")
    movie.write_bytes(b"second, longer render")
    os.utime(movie, ns=(movie.stat().st_atime_ns, movie.stat().st_mtime_ns + 1_000_000_000))
    node.execute()
    assert fake.count("upload") == 2


def test_same_inputs_on_another_site_write_again(fake: FakeShotgun, handle: dict, secrets: dict) -> None:
    node = create(handle, code="SH090", run="execute")
    node.execute()
    secrets["SHOTGRID_URL"] = "https://other.shotgrid.test"
    session = FlowSession(name="Flow Session")
    session.set_parameter_value("project", "Demo")
    session.execute()
    other = session.parameter_output_values["sg"]
    assert other["site"] != handle["site"]
    node.set_parameter_value("sg", other)
    node.execute()
    assert fake.count("create") == 2


def test_partial_failure_keeps_the_writes_that_were_made(fake: FakeShotgun, handle: dict) -> None:
    node = playlist_update(fake, handle, 3, run="execute")
    budget = REGISTRY.for_handle(handle).budget
    before = budget.used
    fake.fail_on = "batch"  # the sg.update works, the sort-order batch (3 writes) fails
    with pytest.raises(RuntimeError, match="1 of 2 calls finished"):
        node.execute()
    assert budget.used - before == 1


def test_dry_run_counts_playlist_order_writes_against_max_writes(fake: FakeShotgun, handle: dict) -> None:
    node = playlist_update(fake, handle, 4, max_writes=4)  # 1 update + 4 sort orders = 5
    variant, text = node.execute()
    assert "would stop: 5 writes is over max writes (4)" in text


def test_rerun_outputs_the_full_records_not_just_type_and_id(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, fields=["code", "sg_status_list"], code="SH090", sg_status_list="wtg", run="execute")
    node.execute()
    first = out(node, "entity")
    fake.row("Shot", first["id"])["sg_status_list"] = "ip"  # changed since: the re-run shows it as it is now
    fake.calls.clear()
    variant, text = node.execute()
    assert text.startswith("Already made") and fake.count("create") == 0
    again = out(node, "entity")
    assert again["id"] == first["id"] and again["code"] == "SH090" and again["sg_status_list"] == "ip"
    assert [c[1][0] for c in fake.calls if c[0] == "find"].count("Shot") == 1


def test_rerun_whose_records_are_gone_says_so_and_writes_nothing(fake: FakeShotgun, handle: dict) -> None:
    node = create(handle, code="SH090", run="execute")
    node.execute()
    fake.delete("Shot", out(node, "entity")["id"])
    with pytest.raises(RerunError, match="can't be found now"):
        node.execute()
    assert fake.count("create") == 1
    node.set_parameter_value("write_again", True)
    node.execute()
    assert fake.count("create") == 2
