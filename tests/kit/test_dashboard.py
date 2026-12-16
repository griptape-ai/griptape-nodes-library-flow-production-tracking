"""The dashboard renders a self-contained page from validated data and maps statuses onto the five states."""

import json
import re

import pytest
from flow_tracking._kit.dashboard import Dashboard, StateMap, render, write


def _payload(html: str) -> dict:
    m = re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', html, re.S)
    assert m, "data block missing"
    return json.loads(m.group(1))  # parsed as-is, as strictly as the page's JSON.parse


def test_render_embeds_validated_data():
    html = render(
        {
            "title": "Morning status",
            "tiles": [{"label": "Open tasks", "value": 42}],
            "sections": [{"type": "markdown", "title": "Summary", "text": "**SEQ010** moved."}],
        }
    )
    data = _payload(html)
    assert data["title"] == "Morning status" and data["tiles"][0]["value"] == 42
    assert data["sections"][0]["type"] == "markdown"
    assert "http" not in re.sub(r"https?://www\.w3\.org", "", html.split("<script")[0])  # no CDN in the head


def test_script_breaking_text_is_escaped():
    html = render({"title": "x", "sections": [{"type": "markdown", "text": "</script><script>alert(1)</script>"}]})
    block = html.split('id="dashboard-data">', 1)[1].split("</script>", 1)[0]
    assert "</script" not in block
    assert _payload(html)["sections"][0]["text"].startswith("</script>")


def test_html_comment_text_stays_valid_json():
    text = "see <!-- note --> and <b>bold</b> & more"
    html = render({"title": "x", "sections": [{"type": "markdown", "text": text}]})
    block = html.split('id="dashboard-data">', 1)[1].split("</script>", 1)[0]
    assert "<" not in block  # no "<!--" or "</script" can reach the HTML parser
    assert _payload(html)["sections"][0]["text"] == text


def test_unknown_state_is_refused():
    with pytest.raises(ValueError):
        Dashboard.model_validate(
            {"title": "x", "sections": [{"type": "status_bars", "rows": [{"label": "A", "counts": {"nope": 1}}]}]}
        )
    with pytest.raises(ValueError):
        StateMap({"ip": "busy"})


def test_state_map_defaults_and_counts():
    states = StateMap({"fin": "done", "ip": "active", "rev": "review", "hld": "hold"}, default="waiting")
    assert states.state("FIN") == "done" and states.state("wtg") == "waiting"
    assert states.counts(["fin", "ip", "ip", "wtg"]) == {"done": 1, "active": 2, "waiting": 1}
    assert states.status("rev", "Pending Review").model_dump() == {"label": "Pending Review", "state": "review"}


def test_write_creates_folders(tmp_path):
    out = write({"title": "x"}, tmp_path / "reports" / "a.html")
    assert out.exists() and out.read_text().startswith("<!doctype html>")
