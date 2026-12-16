from datetime import UTC, datetime
from enum import Enum

import pytest
from flow_tracking._kit.errors import RerunError
from flow_tracking._kit.record import ChangeIndex, ChangeRecord
from flow_tracking._kit.rerun import check_rerun, fingerprint, normalise

KEY = "wf/ShotGrid Create"


class Color(Enum):
    RED = "red"


def test_normalise_is_canonical():
    a = {"b": (1, 2), "a": {"type": "Shot", "id": 5, "name": "SH010"}, "s": {"y", "x"}, "e": Color.RED, "f": 2.0}
    b = {"a": {"id": 5, "type": "Shot", "name": "renamed"}, "s": {"x", "y"}, "b": [1, 2], "e": "red", "f": 2}
    assert normalise(a) == normalise(b)
    assert normalise({"type": "Note", "id": None, "pending": "Create:1"}) == {
        "type": "Note",
        "id": None,
        "pending": "Create:1",
    }


def test_fingerprint_is_stable_and_sensitive():
    fp = fingerprint("sg.create", {"code": "SH010", "project": {"type": "Project", "id": 101}})
    assert fp == fingerprint("sg.create", {"project": {"id": 101, "type": "Project"}, "code": "SH010"})
    assert fp != fingerprint("sg.create", {"code": "SH011", "project": {"type": "Project", "id": 101}})
    assert fp != fingerprint("sg.update", {"code": "SH010", "project": {"type": "Project", "id": 101}})
    assert len(fp) == 64


def _write(tmp_path, fp, outcomes, run="run-1"):
    rec = ChangeRecord(tmp_path, run, clock=lambda: datetime(2026, 12, 4, tzinfo=UTC))
    rec.begin(KEY, fingerprint=fp)
    for i, outcome in enumerate(outcomes):
        seq = rec.planned(node="ShotGrid Create", call="sg.create", entity_type="Version", node_key=KEY, fingerprint=fp)
        if outcome == "done":
            rec.done(seq, ids=[100 + i])
        elif outcome == "failed":
            rec.failed(seq, "boom")
    return rec


def test_same_inputs_reuse_ids(tmp_path):
    fp = fingerprint("sg.create", {"code": "v001"})
    rec = _write(tmp_path, fp, ["done", "done"])
    reuse = check_rerun(ChangeIndex(tmp_path), KEY, fp)
    assert reuse is not None
    assert reuse.ids == [100, 101]
    assert reuse.entities == [{"type": "Version", "id": 100}, {"type": "Version", "id": 101}]
    assert reuse.record == rec.path.name
    assert reuse.message().startswith("Already made Version 100, 101 with these inputs (run run-1)")


def test_write_again_or_new_inputs_write(tmp_path):
    fp = fingerprint("sg.create", {"code": "v001"})
    _write(tmp_path, fp, ["done"])
    assert check_rerun(ChangeIndex(tmp_path), KEY, fp, write_again=True) is None
    assert check_rerun(ChangeIndex(tmp_path), KEY, fingerprint("sg.create", {"code": "v002"})) is None
    assert check_rerun(ChangeIndex(tmp_path), "other/node", fp) is None


def test_partial_run_refuses(tmp_path):
    fp = fingerprint("sg.create", {"code": "v001"})
    _write(tmp_path, fp, ["done", "failed"])
    with pytest.raises(RerunError, match="stopped partway: 1 of 2 writes finished"):
        check_rerun(ChangeIndex(tmp_path), KEY, fp)
    assert check_rerun(ChangeIndex(tmp_path), KEY, fp, write_again=True) is None


def test_planned_without_outcome_counts_as_partial(tmp_path):
    fp = fingerprint("sg.create", {"code": "v001"})
    _write(tmp_path, fp, ["done", "crash"])
    with pytest.raises(RerunError):
        check_rerun(ChangeIndex(tmp_path), KEY, fp)


def test_entity_ids_in_records(tmp_path):
    fp = "fp"
    rec = ChangeRecord(tmp_path, "r")
    rec.begin(KEY, fingerprint=fp)
    seq = rec.planned(node="n", call="sg.batch", entity_type="Shot", node_key=KEY, fingerprint=fp)
    rec.done(seq, ids=[{"type": "Task", "id": 7}, 8])
    reuse = check_rerun(ChangeIndex(tmp_path), KEY, fp)
    assert reuse.entities == [{"type": "Task", "id": 7}, {"type": "Shot", "id": 8}]
