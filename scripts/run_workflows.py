"""Run every shipped workflow headless in a real engine against the real site (`make workflows`).

    UV_PROJECT_ENVIRONMENT=.venv-workflows env -u VIRTUAL_ENV uv run --python 3.12 \\
        --with <standard library checkout> python scripts/run_workflows.py [name ...]

For each workflow, in its own process and its own temp engine dirs (config, data, state, workspace, schema cache):

1. load workflows/<name>.py the way opening it in the editor does, with the standard and Flow Production Tracking libraries;
2. set its inputs (Session's project = $FLOW_TEST_PROJECT, test names marked gtn-test-wf-<tag>);
3. run it as shipped: read-only workflows for real, write workflows on dry run, and check Flow Production Tracking didn't change;
4. write workflows only: switch the write nodes to execute, run again, and check what landed on Flow Production Tracking;
5. check the HTML report exists and holds the data;
6. retire what the test made (the seed data stays) and put back any status it changed.

Writes go only to the sandbox project named by FLOW_TEST_PROJECT: SHOTGRID_WRITE_PROJECTS is forced to it. Secrets
come from ~/.config/griptape_nodes/.env and are never printed.
"""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import secrets as pysecrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

import gtn_canvas  # noqa: E402

ROOT = gtn_canvas.ROOT
WORKFLOWS = ROOT / "flow_production_tracking" / "workflows"
PROJECT = os.environ.get("FLOW_TEST_PROJECT", "")
_project_id: list[int] = []


def project_id() -> int:
    """The sandbox project's id, looked up once by name."""
    if not _project_id:
        from flow_tracking import base, client

        row = client.connect(base.secret).find_one("Project", [["name", "is", PROJECT]], ["id"])
        if not row:
            raise SystemExit(f"no project named {PROJECT!r}")
        _project_id.append(row["id"])
    return _project_id[0]


NAMES = (
    "my_day",
    "morning_status",
    "publish_render",
    "dailies_playlist",
    "shot_setup",
    "ask_tracker",
    "client_delivery_intake",
)
FLOW_TIMEOUT = 900


class Run:
    """One workflow loaded in this process's engine, with helpers for the checks."""

    def __init__(self, name: str, tmp: Path) -> None:
        self.name = name
        self.tmp = tmp
        self.tag = f"gtn-test-wf-{pysecrets.token_hex(3)}"
        self.failed: list[str] = []
        self.made: list[tuple[str, int]] = []
        self.restore: list[tuple[str, int, dict[str, Any]]] = []
        self.eng = gtn_canvas.engine()
        path = WORKFLOWS / f"flow_{name}.py"
        self.eng.context_manager.push_workflow(file_path=str(path))
        workflow = runpy.run_path(str(path), run_name="saved_workflow")
        asyncio.run(workflow["build_workflow"]())
        self.set("Flow Session", "project", PROJECT)

    # ---- engine helpers

    def check(self, ok: bool, what: str) -> bool:
        print(("PASS " if ok else "FAIL ") + f"{self.name}: {what}")
        if not ok:
            self.failed.append(what)
        return ok

    def node(self, name: str) -> Any:
        node = gtn_canvas.obj(name)
        if node is None:
            raise RuntimeError(f"{self.name}: no node {name!r}")
        return node

    def set(self, node: str, parameter: str, value: Any) -> None:
        from griptape_nodes.retained_mode.events.parameter_events import SetParameterValueRequest

        result = self.eng.handle_request(
            SetParameterValueRequest(node_name=node, parameter_name=parameter, value=value)
        )
        self.check(result.succeeded(), f"set {node}.{parameter}")

    def out(self, node: str, parameter: str) -> Any:
        return self.node(node).parameter_output_values.get(parameter)

    def status(self, node: str) -> str:
        found = self.node(node)
        return found.status_text() if hasattr(found, "status_text") else ""

    def run(self, label: str) -> bool:
        from griptape_nodes.retained_mode.events.execution_events import StartFlowRequest
        from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes

        started = time.monotonic()

        async def go() -> Any:
            return await asyncio.wait_for(
                GriptapeNodes.ahandle_request(StartFlowRequest(flow_name="ControlFlow_1")), FLOW_TIMEOUT
            )

        result = asyncio.run(go())
        ok = result.succeeded()
        detail = "" if ok else f": {getattr(result, 'result_details', '')}"[:600]
        return self.check(ok, f"{label} ran to the end in {time.monotonic() - started:.0f}s{detail}")

    def execute(self, *nodes: str) -> None:
        for name in nodes:
            self.set(name, "run", "execute")

    def outputs_dir(self) -> Path:
        return Path(os.environ["GTN_CONFIG_WORKSPACE_DIRECTORY"])

    def change_records(self) -> list[Path]:
        return sorted(self.outputs_dir().rglob("tracker_changes/*.jsonl"))

    def report(self, node: str, *must_contain: str) -> str:
        path = self.out(node, "html_file") or ""
        exists = bool(path) and Path(path).is_file()
        self.check(exists, f"{node} wrote {Path(path).name if path else 'no page'}")
        html = Path(path).read_text(encoding="utf-8") if exists else ""
        for text in must_contain:
            self.check(text in html, f"the page contains {text!r}")
        return html

    # ---- Flow Production Tracking helpers

    def sg(self) -> Any:
        from flow_tracking import base, client

        return client.connect(base.secret)

    def find(self, entity_type: str, filters: list[Any], fields: list[str]) -> list[dict[str, Any]]:
        return self.sg().find(
            entity_type, [["project", "is", {"type": "Project", "id": project_id()}], *filters], fields
        )

    def track(self, entities: Any) -> None:
        for entity in entities if isinstance(entities, list) else [entities]:
            if isinstance(entity, dict) and entity.get("id") and (entity["type"], entity["id"]) not in self.made:
                self.made.append((entity["type"], entity["id"]))

    def cleanup(self) -> None:
        sg = self.sg()
        for entity_type, entity_id, data in self.restore:
            try:
                sg.update(entity_type, entity_id, data)
                print(f"restored {entity_type} {entity_id} {data}")
            except Exception as e:  # noqa: BLE001
                self.check(False, f"restore {entity_type} {entity_id}: {type(e).__name__}")
        retired = []
        for entity_type, entity_id in reversed(self.made):
            try:
                row = sg.find_one(entity_type, [["id", "is", entity_id]], ["project"])
                project = (row or {}).get("project") or {}
                if row and entity_type != "Attachment" and project.get("id") != project_id():
                    self.check(False, f"{entity_type} {entity_id} isn't in {PROJECT}: not retiring it")
                    continue
                if row:
                    sg.delete(entity_type, entity_id)
                    retired.append(f"{entity_type} {entity_id}")
            except Exception as e:  # noqa: BLE001
                retired.append(f"{entity_type} {entity_id} (not retired: {type(e).__name__})")
        print(f"{self.name}: cleanup retired {len(retired)} records in {PROJECT}: {', '.join(retired) or 'none'}")


# ---- the read-only workflows -----------------------------------------------------------------------------------------


def my_day(r: Run) -> None:
    # The artist whose tasks the seed data assigns: FLOW_TEST_ARTIST, a HumanUser name.
    r.set("artist", "text", os.environ.get("FLOW_TEST_ARTIST", ""))
    r.run("my_day")
    tasks = r.out("Find open tasks", "entities") or []
    r.check(len(tasks) > 0, f"Find open tasks found {len(tasks)} tasks assigned to the artist")
    matched = r.out("Latest version per task", "matched") or []
    with_version = [t for t in matched if t.get("Version")]
    r.check(bool(with_version), f"{len(with_version)} tasks have a latest version joined on")
    noted = [t for t in r.out("Open notes per task", "matched") or [] if t.get("Note_count")]
    r.check(bool(noted), f"{len(noted)} tasks have open notes counted")
    html = r.report("Flow Report", "My day", "GTN0")
    r.check(html.count("data:image/") >= len(with_version) > 0, "thumbnails are embedded as data URIs")
    r.check("| GTN0" in (r.out("Flow Report", "markdown") or ""), "the markdown table lists the tasks")
    r.check(not r.change_records(), "read-only: no change record was written")


def morning_status(r: Run) -> None:
    r.run("morning_status")
    facts = r.out("Status facts", "markdown") or ""
    r.check("| GTN010 |" in facts, "Status facts counts tasks per sequence")
    r.check(r.out("Status facts", "html_file") == "", "Status facts writes no page")
    summary = str(r.out("Write the summary", "output") or "")
    r.check(len(summary.strip()) > 40, f"the agent wrote a summary ({len(summary)} chars)")
    r.report("Flow Report", "Morning status", "GTN010", "GTN030", "On hold", "Summary")
    r.check(not r.change_records(), "read-only: no change record was written")


def ask_tracker(r: Run) -> None:
    r.run("ask_tracker")
    for node in ("Shot fields", "Task fields", "Version fields"):
        r.check("sg_status_list |" in (r.out(node, "field_list") or ""), f"{node} gave the agent a field list")
    found = r.node("Find what was asked")
    r.check(
        found.get_parameter_value("entity_type") == "Task",
        f"the agent picked {found.get_parameter_value('entity_type')!r}",
    )
    filters = found.get_parameter_value("filters")
    print(f"  agent filters: {json.dumps(filters)[:300]}")
    entities = r.out("Find what was asked", "entities") or []
    r.check(len(entities) > 0, f"Find ran the agent's filters and found {len(entities)} records")
    answer = str(r.out("Answer", "output") or "")
    r.check("GTN" in answer, f"the answer names shots: {answer[:200]!r}")
    r.check(not r.change_records(), "read-only: no change record was written")


# ---- the write workflows ---------------------------------------------------------------------------------------------


def make_render(folder: Path, name: str) -> Path:
    out = folder / f"{name}.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=1"]
        + ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)],
        check=True,
    )
    return out


def publish_render(r: Run) -> None:
    shot_code, task_name = "GTN010_0010", "Comp"
    task = r.find("Task", [["entity.Shot.code", "is", shot_code], ["content", "is", task_name]], ["sg_status_list"])
    if not r.check(len(task) == 1, f"the seed has {shot_code} {task_name} (make seed)"):
        return
    r.restore.append(("Task", task[0]["id"], {"sg_status_list": task[0]["sg_status_list"]}))
    if task[0]["sg_status_list"] == "rev":
        r.sg().update("Task", task[0]["id"], {"sg_status_list": "ip"})
    version_name = f"{r.tag}_comp_v001"
    render = make_render(r.tmp, version_name)
    r.set("render_file", "text", str(render))
    r.set("shot_code", "text", shot_code)
    r.set("task_name", "text", task_name)
    r.set("version_name", "text", version_name)
    r.set("description", "text", "gtn-test: publish_render workflow test")
    r.run("dry run")
    r.check(r.status("Create the version").startswith("Dry run: 1 sg.create call on Version"), "Create dry run")
    r.check(r.status("Upload the movie").startswith("Dry run, after Create the version"), "movie upload dry run")
    r.check(r.status("Upload the thumbnail").startswith("Dry run, after Create the version"), "thumbnail dry run")
    r.check(
        "sg_status_list" in r.status("Set the task to rev") and '-> "rev"' in r.status("Set the task to rev"),
        f"Update dry run shows old -> new: {r.status('Set the task to rev')[:120]}",
    )
    r.check(not r.find("Version", [["code", "is", version_name]], ["id"]), "dry run wrote nothing")
    r.execute("Create the version", "Upload the movie", "Upload the thumbnail", "Set the task to rev")
    r.run("execute")
    version = r.out("Create the version", "entity") or {}
    r.track(version)
    for node in ("Upload the movie", "Upload the thumbnail"):
        r.track(r.out(node, "attachments") or [])
    rows = r.find("Version", [["code", "is", version_name]], ["entity", "sg_task", "sg_uploaded_movie", "image"])
    if r.check(len(rows) == 1, "the Version is on Flow Production Tracking"):
        row = rows[0]
        r.check((row["entity"] or {}).get("name") == shot_code, "linked to the shot")
        r.check((row["sg_task"] or {}).get("id") == task[0]["id"], "linked to the task")
        r.check(bool(row["sg_uploaded_movie"]), "the movie is in sg_uploaded_movie")
    for node in ("Upload the movie", "Upload the thumbnail"):
        r.check(r.status(node).startswith("Executed"), f"{node}: {r.status(node)[:120]}")
    now = r.sg().find_one("Task", [["id", "is", task[0]["id"]]], ["sg_status_list"])
    r.check(now["sg_status_list"] == "rev", "the task is now rev")
    r.check(bool(r.change_records()), "execute left a change record")


def dailies_playlist(r: Run) -> None:
    since = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
    name = f"{r.tag}-dailies"
    r.set("since", "text", since)
    r.set("playlist_name", "text", name)
    # Other data in the sandbox project can have many versions pending review: keep this test to the GTN demo.
    r.set("Versions pending review", "filters", [["sg_status_list", "is", "rev"], ["code", "starts_with", "GTN"]])
    r.run("dry run")
    versions = r.out("Versions pending review", "entities") or []
    r.check(len(versions) >= 2, f"{len(versions)} versions pending review since {since}")
    created = [v.get("created_at") for v in versions]
    r.check(created == sorted(created), "oldest submission first")
    r.check(r.status("Create the playlist").startswith("Dry run: 1 sg.create call on Playlist"), "Create dry run")
    r.check("plays in this order" in r.status("Add the versions in order"), "the dry run shows the order")
    r.check(not r.find("Playlist", [["code", "is", name]], ["id"]), "dry run wrote nothing")
    r.report("Flow Report", "Dailies", versions[0]["code"] if versions else "GTN")
    r.execute("Create the playlist", "Add the versions in order")
    r.run("execute")
    playlist = r.out("Create the playlist", "entity") or {}
    r.track(playlist)
    conns = r.sg().find(
        "PlaylistVersionConnection",
        [["playlist", "is", {"type": "Playlist", "id": playlist.get("id") or 0}]],
        ["version", "sg_sort_order"],
    )
    conns.sort(key=lambda c: c["sg_sort_order"] or 0)
    r.check(len(conns) == len(versions), f"the playlist holds {len(conns)} versions")
    r.check([c["version"]["id"] for c in conns] == [v["id"] for v in versions], "in submission order (sg_sort_order)")


def shot_setup(r: Run) -> None:
    seq = r.tag
    shots = [f"{r.tag}_{n:04d}" for n in (10, 20, 30)]
    r.set("sequence_code", "text", seq)
    r.set("shot_list", "text", "\n".join(shots))
    r.set("steps", "text", "Animation, Light, Comp")
    r.run("dry run")
    r.check(len(r.out("Find the steps", "entities") or []) == 3, "found the three Shot steps")
    pending = r.out("All tasks", "output") or []
    r.check(len(pending) == 9, f"dry run would make 9 tasks ({len(pending)})")
    r.check(not r.find("Sequence", [["code", "is", seq]], ["id"]), "dry run wrote nothing")
    r.report("Flow Report", "Shot setup", shots[0])
    r.execute("Create the sequence", "Create the shots", "Create the tasks")
    r.run("execute")
    seq_rows = r.find("Sequence", [["code", "is", seq]], ["id"])
    shot_rows = r.find("Shot", [["code", "in", shots]], ["code", "sg_sequence"])
    task_rows = r.find("Task", [["entity", "in", shot_rows]], ["content", "step", "entity"]) if shot_rows else []
    r.track([{"type": "Sequence", "id": s["id"]} for s in seq_rows])  # parents first: cleanup retires in reverse
    r.track(shot_rows)
    r.track(task_rows)
    r.check(len(seq_rows) == 1, "one Sequence")
    r.check(
        len(shot_rows) == 3 and all(s["sg_sequence"]["id"] == seq_rows[0]["id"] for s in shot_rows), "three Shots in it"
    )
    r.check(len(task_rows) == 9, f"nine Tasks, one per step per shot ({len(task_rows)})")
    r.check(sorted({t["content"] for t in task_rows}) == ["Animation", "Comp", "Light"], "named after their steps")
    r.run("execute again")
    again = r.find("Task", [["entity", "in", shot_rows]], ["id"])
    r.check(
        len(again) == 9 and len(r.find("Shot", [["code", "in", shots]], ["id"])) == 3, "running again makes nothing new"
    )


def make_delivery(r: Run) -> Path:
    script = ROOT / "scripts" / "make_client_delivery.py"
    result = subprocess.run(
        ["uv", "run", "--no-project", "--with", "pillow", "python", str(script), str(r.tmp / "delivery")]
        + ["--shots", "4", "--prefix", f"{r.tag}_", "--seq", f"{r.tag}-seq"],
        capture_output=True,
        text=True,
        check=True,
        env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"},
    )
    return Path(result.stdout.strip().splitlines()[-1])


def frame_count(path: Path) -> int:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_frames",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(result.stdout.strip() or 0)


def client_delivery_intake(r: Run) -> None:
    folder = make_delivery(r)
    import csv

    rows = list(csv.DictReader((folder / "cut_list.csv").open()))
    codes = [row["shot"] for row in rows]
    r.set("delivery_folder", "text", str(folder))
    r.run("dry run")
    for row in rows:
        clips = list(r.outputs_dir().rglob(f"{row['shot']}_edit_ref*.mp4"))
        if not r.check(len(clips) >= 1, f"clip cut for {row['shot']}"):
            continue
        frames, wanted = frame_count(clips[0]), int(row["frames"])
        # Strict, the last shot included: it ends on the edit's last frame, where an unfixed Trim Video cuts short.
        r.check(frames == wanted, f"{row['shot']}: {frames} frames, cut list says {wanted}")
    r.check(r.status("Create the shots").startswith(f"Dry run: {len(rows)} sg.create calls on Shot"), "shots dry run")
    r.check(r.status("Upload the clips").startswith("Dry run, after Create the versions"), "upload dry run")
    r.check(not r.find("Shot", [["code", "in", codes]], ["id"]), "dry run wrote nothing")
    r.report("Flow Report", "Client delivery intake", codes[0], rows[0]["description"])
    r.execute("Create the sequence", "Create the shots", "Create the versions", "Upload the clips")
    r.run("execute")
    shots = r.find("Shot", [["code", "in", codes]], ["code", "sg_cut_in", "sg_cut_out", "sg_sequence", "description"])
    versions = r.find("Version", [["entity", "in", shots]], ["code", "sg_uploaded_movie"]) if shots else []
    seqs = r.find("Sequence", [["code", "is", f"{r.tag}-seq"]], ["id"])
    r.track([{"type": "Sequence", "id": s["id"]} for s in seqs])  # parents first: cleanup retires in reverse
    r.track(shots)
    r.track(versions)
    r.track(r.out("Upload the clips", "attachments") or [])
    r.check(len(shots) == len(rows), f"{len(shots)} shots made")
    by_code = {s["code"]: s for s in shots}
    r.check(
        all(
            by_code.get(row["shot"], {}).get("sg_cut_in") == int(row["cut_in"])
            and by_code.get(row["shot"], {}).get("sg_cut_out") == int(row["cut_out"])
            for row in rows
        ),
        "cut in and out match the cut list",
    )
    r.check(
        len(versions) == len(rows) and all(v["sg_uploaded_movie"] for v in versions),
        "each shot has an edit_ref Version with its clip",
    )
    r.report("Flow Report", "Client delivery intake", codes[-1])


TESTS: dict[str, Callable[[Run], None]] = {
    "my_day": my_day,
    "morning_status": morning_status,
    "publish_render": publish_render,
    "dailies_playlist": dailies_playlist,
    "shot_setup": shot_setup,
    "ask_tracker": ask_tracker,
    "client_delivery_intake": client_delivery_intake,
}


def run_one(name: str) -> int:
    tmp = gtn_canvas.isolate(f"flow-wf-{name}-")
    gtn_canvas.load_secrets()
    run = Run(name, tmp)
    try:
        TESTS[name](run)
    except Exception as e:  # noqa: BLE001
        run.check(False, f"stopped: {type(e).__name__}: {e}"[:600])
    finally:
        run.cleanup()
    shutil.rmtree(tmp, ignore_errors=True)
    return 1 if run.failed else 0


def main() -> None:
    names = sys.argv[1:] or list(NAMES)
    if len(names) == 1:
        sys.exit(run_one(names[0]))
    failed = []
    for name in names:
        print(f"\n=== {name}")
        result = subprocess.run([sys.executable, __file__, name], check=False)
        if result.returncode:
            failed.append(name)
    print(f"\nworkflows: {len(names) - len(failed)} of {len(names)} passed" + (f"; failed: {failed}" if failed else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    tempfile.tempdir = None
    main()
