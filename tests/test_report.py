"""Flow Report: dashboard data from records, the markdown, thumbnails as data URIs, the page on disk."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from flow_tracking import report
from flow_tracking.report import DEFAULT_STATE_MAP, FlowReport, build, parse_state_map, value_of

from tests.conftest import out

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
SEQ10 = {"type": "Sequence", "id": 1, "name": "GTN010"}
SEQ20 = {"type": "Sequence", "id": 2, "name": "GTN020"}


def task(n: int, status: str, seq: dict, updated: str = "2026-12-01T10:00:00Z", **extra) -> dict:
    return {
        "type": "Task",
        "id": n,
        "content": f"Comp {n}",
        "sg_status_list": status,
        "entity": {"type": "Shot", "id": 100 + n, "name": f"GTN_{n:04d}"},
        "entity.Shot.sg_sequence": seq,
        "updated_at": updated,
        "project": {"type": "Project", "id": 101, "name": "Demo"},
        **extra,
    }


ROWS = [
    task(1, "fin", SEQ10),
    task(2, "ip", SEQ10, updated="2026-12-08T08:00:00Z"),
    task(3, "hld", SEQ20),
    task(4, "rev", SEQ20),
    task(5, "custom", SEQ20),
]


def section(data: dict, kind: str) -> dict:
    return next(s for s in data["sections"] if s["type"] == kind)


def test_value_of_reads_shotgrid_keys_and_nested_joins() -> None:
    row = {"entity.Shot.sg_sequence": SEQ10, "Version": {"code": "v1", "entity.Shot.code": "SH1"}}
    assert value_of(row, "entity.Shot.sg_sequence") == SEQ10
    assert value_of(row, "Version.code") == "v1"
    assert value_of(row, "Version.entity.Shot.code") == "SH1"
    assert value_of(row, "missing.path") is None


def test_status_by_group_counts_states_per_sequence() -> None:
    data, markdown = build(ROWS, title="Morning", group_by="entity.Shot.sg_sequence", layout="status by group")
    bars = section(data, "status_bars")
    assert bars["group_label"] == "Sequence"
    assert bars["rows"] == [
        {"label": "GTN010", "counts": {"done": 1, "active": 1}},
        {"label": "GTN020", "counts": {"hold": 1, "review": 1, "waiting": 1}},  # unknown codes count as waiting
    ]
    assert not any(s["type"] == "table" for s in data["sections"])
    assert {t["label"]: t["value"] for t in data["tiles"]} == {
        "Tasks": 5,
        "In progress": 1,
        "In review": 1,
        "On hold": 1,
        "Done": 1,
    }
    assert "| GTN020 | 0 | 0 | 1 | 1 | 1 |" in markdown
    assert data["project"] == "Demo"


def test_hold_list_and_recent_list() -> None:
    data, markdown = build(ROWS, title="M", group_by="entity.Shot.sg_sequence", recent_field="updated_at", now=NOW)
    holds = [s for s in data["sections"] if s["type"] == "list"][0]
    assert [i["title"] for i in holds["items"]] == ["GTN_0003 · Comp 3"]
    assert holds["items"][0]["status"] == {"label": "On Hold", "state": "hold"}
    recent = [s for s in data["sections"] if s["type"] == "list"][1]
    assert [i["title"] for i in recent["items"]] == ["GTN_0002 · Comp 2"]
    assert "Updated in the last 24 hours (1):" in markdown and "On hold (1):" in markdown


def test_table_columns_statuses_and_summary_first() -> None:
    data, _ = build(
        ROWS,
        title="T",
        summary="**All good.**",
        layout="table",
        columns=["entity", "content", "sg_status_list", "updated_at"],
    )
    assert data["sections"][0] == {"type": "markdown", "title": "Summary", "text": "**All good.**"}
    table = section(data, "table")
    assert [c["kind"] for c in table["columns"]] == ["text", "text", "status", "date"]
    assert table["rows"][0]["c0"] == "GTN_0001"
    assert table["rows"][0]["c2"] == {"label": "Final", "state": "done"}
    _, markdown = build(ROWS, title="T", layout="table", columns=["entity", "content", "sg_status_list"])
    assert "| Link | Content | Status |" in markdown and "| GTN_0001 | Comp 1 | Final |" in markdown


def test_thumbnails_are_embedded_once_per_url(monkeypatch: pytest.MonkeyPatch) -> None:
    fetched = []

    def fake_fetch(url: str) -> tuple[bytes, str]:
        fetched.append(url)
        return b"\xff\xd8jpeg", "image/jpeg"

    monkeypatch.setattr(report, "fetch", fake_fetch)
    rows = [
        {**ROWS[0], "Version": {"code": "v1", "image": "https://sg/thumb.jpg?sig=1"}},
        {**ROWS[1], "Version": {"code": "v2", "image": "https://sg/thumb.jpg?sig=1"}},
        {**ROWS[2], "Version": None},
    ]
    data, _ = build(rows, title="My day", layout="table", columns=["content"], thumbnail_field="Version.image")
    table = section(data, "table")
    assert table["columns"][0] == {"key": "c0", "label": "", "kind": "thumbnail"}
    assert table["rows"][0]["c0"].startswith("data:image/jpeg;base64,")
    assert table["rows"][2]["c0"] is None
    assert fetched == ["https://sg/thumb.jpg?sig=1"]


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def test_local_thumbnails_come_only_from_the_outputs_as_real_images(fake, tmp_path) -> None:
    downloads = tmp_path / "outputs" / "flow_downloads"
    downloads.mkdir(parents=True)
    (downloads / "thumb.png").write_bytes(PNG)
    (downloads / "noext").write_bytes(PNG)
    (downloads / "fake.png").write_bytes(b"not an image")
    secret = tmp_path / "credentials"
    secret.write_bytes(PNG)  # even image bytes outside the outputs stay unread
    (downloads / "link.png").symlink_to(secret)
    cache: dict = {}
    assert report.data_uri(str(downloads / "thumb.png"), cache).startswith("data:image/png;base64,")
    assert report.data_uri(f"file://{downloads / 'noext'}", cache).startswith("data:image/png;base64,")
    assert report.data_uri(str(downloads / "fake.png"), cache) is None
    assert report.data_uri(str(secret), cache) is None
    assert report.data_uri(str(downloads / ".." / ".." / "credentials"), cache) is None
    assert report.data_uri(str(downloads / "link.png"), cache) is None


def test_image_kind_reads_magic_bytes() -> None:
    assert report.image_kind(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert report.image_kind(b"GIF89a...") == "image/gif"
    assert report.image_kind(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
    assert report.image_kind(b"[default]\naws_access_key_id=") is None


def test_pending_records_are_marked_as_not_made() -> None:
    rows = [{"type": "Shot", "id": None, "pending": "Flow Create:1", "name": "GTN_0010"}]
    data, markdown = build(rows, title="Intake", layout="table", status_field="", columns=["name"])
    assert "not made yet" in data["footer"] and "not made yet" in markdown


def test_state_map_parsing() -> None:
    assert parse_state_map("") == DEFAULT_STATE_MAP
    assert parse_state_map('{"x": "done"}') == {"x": "done"}
    with pytest.raises(ValueError, match="unknown state"):
        parse_state_map({"x": "finished"})
    with pytest.raises(ValueError, match="must be JSON"):
        parse_state_map("{not json")


def test_node_writes_the_page_into_the_outputs(fake, tmp_path) -> None:
    node = FlowReport(name="report")
    node.set_parameter_value("entities", ROWS)
    node.set_parameter_value("title", "Morning status")
    node.set_parameter_value("group_by", "entity.Shot.sg_sequence")
    node.set_parameter_value("file_name", "morning status")
    assert "sg_status_list" in node.choices_of("columns")
    variant, text = node.execute()
    path = out(node, "html_file")
    assert variant == "success" and path.endswith("reports/morning_status.html")
    html = open(path, encoding="utf-8").read()
    assert "Morning status" in html and "GTN020" in html
    assert out(node, "dashboard")["title"] == "Morning status"
    assert out(node, "markdown").startswith("## Morning status")
    node.set_parameter_value("file_name", "")
    _, text = node.execute()
    assert out(node, "html_file") == "" and "No page written" in text


def test_node_reads_wired_json_text(fake) -> None:
    node = FlowReport(name="report")
    node.set_parameter_value("entities", json.dumps(ROWS[:2]))
    node.set_parameter_value("file_name", "")
    node.execute()
    assert out(node, "dashboard")["tiles"][0] == {"label": "Tasks", "value": 2}


def test_related_entity_refs_join_on_type_and_id() -> None:
    rows = [{"type": "Shot", "id": 12, "code": "SH012"}, {"type": "Asset", "id": 12, "code": "chair"}]
    versions = [
        {"type": "Version", "id": 1, "code": "asset_v001", "entity": {"type": "Asset", "id": 12}},
        {"type": "Version", "id": 2, "code": "shot_v001", "entity": {"type": "Shot", "id": 12}},
    ]
    joined = report.join_related(rows, versions, "entity")
    assert [r["related"]["code"] for r in joined] == ["shot_v001", "asset_v001"]
    lone = report.join_related(rows[:1], versions[:1], "entity")
    assert lone[0]["related"] is None  # Asset 12 isn't Shot 12
    plain = report.join_related(rows[:1], [{"code": "v", "entity.Shot.id": 12}], "entity.Shot.id")
    assert plain[0]["related"]["code"] == "v"  # plain id values still compare with the row's id


def test_path_as_label_names_groups_and_columns() -> None:
    data, markdown = build(
        ROWS,
        title="T",
        group_by="entity.Shot.sg_sequence as Seq",
        columns=["entity as Shot", "content", "sg_status_list as State"],
    )
    bars = section(data, "status_bars")
    assert bars["group_label"] == "Seq" and bars["title"] == "Tasks by seq"
    assert [r["label"] for r in bars["rows"]] == ["GTN010", "GTN020"]
    table = section(data, "table")
    assert [c["label"] for c in table["columns"]] == ["Shot", "Content", "State"]
    assert table["columns"][2]["kind"] == "status" and table["rows"][0]["c0"] == "GTN_0001"
    assert "| Shot | Content | State |" in markdown


def test_related_joins_versions_onto_tasks_like_ftrack() -> None:
    versions = [
        {"type": "Version", "id": 91, "code": "comp_v002", "sg_task": {"type": "Task", "id": 1, "name": "Comp 1"}},
        {"type": "Version", "id": 90, "code": "comp_v001", "sg_task": {"type": "Task", "id": 1}},
        {"type": "Version", "id": 92, "code": "by_name", "shot": "Comp 3"},
    ]
    data, markdown = build(
        ROWS[:3],
        title="T",
        layout="table",
        columns=["content", "related.code"],
        related=versions,
        related_key="sg_task",
    )
    table = section(data, "table")
    assert [c["label"] for c in table["columns"]] == ["Content", "Latest code"]
    assert [r["c1"] for r in table["rows"]] == ["comp_v002", "", ""]  # first related wins
    data, _ = build(ROWS[:3], title="T", layout="table", columns=["related.code"], related=versions, related_key="shot")
    assert [r["c0"] for r in section(data, "table")["rows"]] == ["", "", "by_name"]  # falls back to the row's name


def test_report_layout_follows_the_shared_spec(fake) -> None:
    node = FlowReport(name="report")
    names = [p.name for p in node.parameters]
    order = ["sg", "title", "subtitle", "entities", "summary", "layout", "group_by", "status_field", "state_map"]
    order += ["columns", "thumbnail_field", "hold_list", "related", "related_key", "recent_field", "recent_hours"]
    order += ["file_name", "noun", "tiles", "html_file", "markdown", "dashboard"]
    assert [n for n in names if n in order] == order


def test_noun_and_own_tiles(fake) -> None:
    rows = [{"shot": "A", "status": "ip"}, {"shot": "B", "status": "hld"}]
    tiles = [
        {"label": "Shots to deliver", "value": 1},
        {"label": "Over bid", "value": "+5 days", "delta": {"text": "since Monday", "good": False}},
        {"bad": "ignored"},
    ]
    data, markdown = build(
        rows,
        title="T",
        layout="table",
        columns=["shot", "status"],
        noun="shot",
        status_field="status",
        given_tiles=tiles,
    )
    assert data["tiles"] == tiles[:2]
    assert "shots to deliver: 1, over bid: +5 days" in markdown and markdown.count("2 shots") == 1
    node = FlowReport(name="report")
    node.set_parameter_value("entities", rows)
    node.set_parameter_value("noun", "shot")
    node.set_parameter_value("tiles", tiles)
    node.set_parameter_value("file_name", "")
    _, text = node.execute()
    assert text.startswith("Report on 2 shots.") and out(node, "dashboard")["tiles"] == tiles[:2]
