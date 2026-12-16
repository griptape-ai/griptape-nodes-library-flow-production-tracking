import json
from datetime import UTC, date, datetime

import pytest
from flow_tracking._kit.models import Ref
from flow_tracking._kit.record import RECORD_DIR, ChangeIndex, ChangeRecord, node_key, safe_run_name

FIXED = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def record(tmp_path, run="20261204T120000-abc123"):
    return ChangeRecord(tmp_path, run, tracker="shotgrid", clock=lambda: FIXED)


def test_path_is_one_file_per_run(tmp_path):
    rec = record(tmp_path)
    assert rec.path == tmp_path / RECORD_DIR / "2026-12-04-20261204T120000-abc123.jsonl"
    other = ChangeRecord(tmp_path, "r/../x y", today=date(2026, 1, 2))
    assert other.path.name == "2026-01-02-r-..-x-y.jsonl"
    assert safe_run_name("///") == "run"


def test_planned_then_done_lines(tmp_path):
    rec = record(tmp_path)
    seq = rec.planned(
        node="ShotGrid Create",
        call="sg.create",
        entity_type="Note",
        new={"subject": "hi"},
        node_key="wf/ShotGrid Create",
        fingerprint="fp1",
    )
    rec.done(seq, ids=[123])
    lines = [json.loads(x) for x in rec.path.read_text().splitlines()]
    assert [line["status"] for line in lines] == ["planned", "done"]
    assert lines[0]["ids"] == [] and lines[1]["ids"] == [123]
    for line in lines:
        assert set(line) == {
            "v",
            "ts",
            "run",
            "seq",
            "status",
            "tracker",
            "node",
            "node_key",
            "call",
            "entity_type",
            "ids",
            "old",
            "new",
            "error",
            "fingerprint",
        }
        assert line["seq"] == seq == 1
        assert line["new"] == {"subject": "hi"}


def test_failed_keeps_old_values_and_error(tmp_path):
    rec = record(tmp_path)
    seq = rec.planned(
        node="ShotGrid Update",
        call="sg.update",
        entity_type="Shot",
        ids=[5],
        old={"sg_status_list": "ip"},
        new={"sg_status_list": "fin"},
    )
    rec.failed(seq, RuntimeError("Permission denied"))
    last = rec.lines()[-1]
    assert last["status"] == "failed" and last["error"] == "Permission denied"
    assert last["old"] == {"sg_status_list": "ip"} and last["ids"] == [5]


def test_done_without_planned_is_an_error(tmp_path):
    with pytest.raises(KeyError, match="Call planned"):
        record(tmp_path).done(99)


def test_seq_continues_across_records_for_the_same_run(tmp_path):
    a = record(tmp_path, run="shared-run")
    b = record(tmp_path, run="shared-run")
    assert a.planned(node="A", call="sg.create", entity_type="Shot") == 1
    assert b.planned(node="B", call="sg.create", entity_type="Shot") == 2


def test_values_that_are_not_json_are_written(tmp_path):
    rec = record(tmp_path)
    rec.planned(
        node="A",
        call="sg.create",
        entity_type="Shot",
        new={"project": Ref(type="Project", id=1), "when": FIXED, "tags": {"a"}},
    )
    line = rec.lines()[0]
    assert line["new"]["project"] == {"type": "Project", "id": 1, "name": ""}
    assert line["new"]["when"] == FIXED.isoformat()
    assert line["new"]["tags"] == ["a"]


def test_broken_line_does_not_hide_the_rest(tmp_path):
    rec = record(tmp_path)
    rec.planned(node="A", call="sg.create", entity_type="Shot")
    with open(rec.path, "a") as fh:
        fh.write('{"cut short\n')
    rec.planned(node="A", call="sg.create", entity_type="Shot")
    assert [line["seq"] for line in rec.lines()] == [1, 2]


def test_index_holds_latest_entries_per_node_key(tmp_path):
    key = node_key("shots.py", "ShotGrid Create")
    assert key == "shots.py/ShotGrid Create"
    rec = record(tmp_path, run="run-1")
    rec.begin(key, fingerprint="fp1")
    s1 = rec.planned(node="ShotGrid Create", call="sg.create", entity_type="Version", node_key=key, fingerprint="fp1")
    rec.done(s1, ids=[11])
    s2 = rec.planned(node="ShotGrid Create", call="sg.create", entity_type="Version", node_key=key, fingerprint="fp1")
    rec.done(s2, ids=[12])
    entry = ChangeIndex(tmp_path).get(key)
    assert entry is not None
    assert entry["run"] == "run-1" and entry["record"] == rec.path.name and entry["fingerprint"] == "fp1"
    assert [(e["seq"], e["status"], e["ids"]) for e in entry["entries"]] == [(s1, "done", [11]), (s2, "done", [12])]

    # A later run replaces the node's entry.
    rec2 = record(tmp_path, run="run-2")
    rec2.begin(key, fingerprint="fp2")
    replaced = ChangeIndex(tmp_path).get(key)
    assert replaced is not None and replaced["entries"] == [] and replaced["run"] == "run-2"


def test_broken_index_is_treated_as_empty(tmp_path):
    index = ChangeIndex(tmp_path)
    index.path.parent.mkdir(parents=True)
    index.path.write_text("{not json")
    assert index.get("x") is None
    index.update("x", lambda _old: {"run": "r", "entries": []})
    assert index.get("x") == {"run": "r", "entries": []}
    index.update("x", lambda _old: None)
    assert index.get("x") is None
