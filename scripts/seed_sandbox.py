"""Seed (or retire) the demo data the workflows run against, in one sandbox project only.

    make seed      # env -u VIRTUAL_ENV uv run --with pillow python scripts/seed_sandbox.py seed
    make unseed    # ... scripts/seed_sandbox.py unseed

The project and the artist come from the environment, never from this file:

    FLOW_TEST_PROJECT       the sandbox project's name
    FLOW_TEST_PROJECT_ID    its id; both must match before anything is written
    FLOW_TEST_ASSIGNEE_ID   optional: a HumanUser id to assign some demo tasks to (someone who agreed to it).
                            Unset: no task is assigned, and My day finds nothing.

Everything is clearly synthetic and marked: sequences GTN010-GTN040, shots GTN010_0010..., versions named after their
shot and step, notes whose subject starts with "gtn-demo". Seeding is idempotent: records that already exist (same
name, same parent) are reused, so running it twice makes nothing new.

What it makes:
- 4 sequences, 14 shots with cut in and out;
- 3 tasks per shot (Animation, Light, Comp) with statuses spread across fin, ip, rev, wtg, rdy and hld, a bid
  (est_in_mins) and a due date. Some tasks are assigned to FLOW_TEST_ASSIGNEE_ID, and to nobody else;
- a Version per task that has work (ip, rev, fin), two for tasks pending review (v001 viewed, v002 pending), each
  with a generated thumbnail; versions pending review also get a short generated movie in sg_uploaded_movie;
- 6 notes on tasks, with no addressings, so Flow Production Tracking emails nobody.

unseed retires all of it (sg.delete, revivable from the trash) and prints the counts.

Safety: the project is checked by id AND name before anything is written. No other project is read for writing,
nobody but FLOW_TEST_ASSIGNEE_ID is assigned, and no note has addressings.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

PROJECT: dict[str, Any] = {"type": "Project", "id": 0}  # set by connect() from FLOW_TEST_PROJECT_ID
PROJECT_NAME = ""
ASSIGNEE: dict[str, Any] | None = None  # set by connect() from FLOW_TEST_ASSIGNEE_ID
MARK = "gtn-demo"
STEPS: dict[str, int] = {"Animation": 0, "Light": 0, "Comp": 0}  # step ids, looked up by code in connect()
SEQUENCES = {"GTN010": 4, "GTN020": 4, "GTN030": 3, "GTN040": 3}
BID_MINUTES = {"Animation": 3 * 480, "Light": 2 * 480, "Comp": 2 * 480}

#: Task status per sequence and step, cycled over the sequence's shots: a spread a producer would recognise.
PLAN: dict[str, dict[str, list[str]]] = {
    "GTN010": {"Animation": ["fin"], "Light": ["fin", "fin", "rev", "fin"], "Comp": ["rev", "ip", "fin", "ip"]},
    "GTN020": {"Animation": ["fin", "rev"], "Light": ["ip", "rev", "ip", "hld"], "Comp": ["wtg", "rdy", "ip", "hld"]},
    "GTN030": {"Animation": ["ip", "rdy", "hld"], "Light": ["wtg"], "Comp": ["wtg"]},
    "GTN040": {"Animation": ["fin"], "Light": ["fin", "rev", "fin"], "Comp": ["ip", "rev", "rdy"]},
}
#: Versions per task status: (version number, version status). A task pending review has an older viewed version too,
#: so "latest version per task" has something to choose between.
VERSIONS = {"fin": [(1, "apr")], "rev": [(1, "vwd"), (2, "rev")], "ip": [(1, "na")]}
COLOURS = ["#2a78d6", "#eb6834", "#1baf7a", "#6250d6", "#e34948", "#eda100", "#008300", "#e87ba4"]
NOTES = [
    ("GTN010_0020", "Comp", "opn", "Edge of the matte chatters on frames 1020-1030."),
    ("GTN010_0010", "Comp", "opn", "Grade is close; warm the highlights a touch."),
    ("GTN020_0020", "Light", "opn", "Key light reads too flat against the plate."),
    ("GTN020_0040", "Comp", "opn", "On hold until editorial confirms the new cut."),
    ("GTN040_0020", "Comp", "clsd", "Approved by sup, nothing more to do."),
    ("GTN010_0020", "Comp", "ip", "Roto fix in progress, new version tonight."),
]


def connect() -> Any:
    env = Path.home() / ".config/griptape_nodes/.env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if line.startswith("SHOTGRID_") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    missing = [k for k in ("SHOTGRID_URL", "SHOTGRID_SCRIPT_NAME", "SHOTGRID_API_KEY") if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing {', '.join(missing)} (Settings > API Keys & Secrets, or ~/.config/griptape_nodes/.env)")
    from shotgun_api3.shotgun import Shotgun

    sg = Shotgun(
        os.environ["SHOTGRID_URL"],
        script_name=os.environ["SHOTGRID_SCRIPT_NAME"],
        api_key=os.environ["SHOTGRID_API_KEY"],
    )
    global PROJECT_NAME, ASSIGNEE  # noqa: PLW0603 - set once, before anything is read or written
    PROJECT_NAME = os.environ.get("FLOW_TEST_PROJECT", "").strip()
    project_id = os.environ.get("FLOW_TEST_PROJECT_ID", "").strip()
    if not PROJECT_NAME or not project_id.isdigit():
        sys.exit("Set FLOW_TEST_PROJECT (name) and FLOW_TEST_PROJECT_ID (id) to a sandbox project you may write in.")
    PROJECT["id"] = int(project_id)
    project = sg.find_one("Project", [["id", "is", PROJECT["id"]]], ["name"])
    if not project or project.get("name") != PROJECT_NAME:
        sys.exit(f"Project {PROJECT['id']} isn't {PROJECT_NAME!r} on this site: refusing to write.")
    assignee = os.environ.get("FLOW_TEST_ASSIGNEE_ID", "").strip()
    ASSIGNEE = {"type": "HumanUser", "id": int(assignee)} if assignee.isdigit() else None
    for step in sg.find("Step", [["code", "in", list(STEPS)], ["entity_type", "is", "Shot"]], ["code"]):
        row = dict(step)
        STEPS[row["code"]] = row["id"]
    if not all(STEPS.values()):
        sys.exit(f"The site has no Shot steps named {', '.join(k for k, v in STEPS.items() if not v)}.")
    return sg


def in_project(filters: list[Any]) -> list[Any]:
    return [["project", "is", PROJECT], *filters]


def get_or_create(sg: Any, entity_type: str, filters: list[Any], data: dict[str, Any], made: dict[str, int]) -> dict:
    found = sg.find_one(entity_type, in_project(filters), list(data))
    if found:
        return found
    assert data.get("project", PROJECT) == PROJECT  # noqa: S101 - never write outside the sandbox project
    record = sg.create(entity_type, {**data, "project": PROJECT})
    made[entity_type] = made.get(entity_type, 0) + 1
    return record


# ---- generated media ------------------------------------------------------------------------------------------------


def _font(size: int) -> Any:
    from PIL import ImageFont

    for name in ("Helvetica.ttc", "Arial.ttf", "DejaVuSans.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def frame(path: Path, title: str, subtitle: str, colour: str, size: tuple[int, int] = (640, 360)) -> Path:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", size, colour)
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.text((w // 2, h // 2 - 20), title, fill="white", font=_font(h // 8), anchor="mm")
    draw.text((w // 2, h // 2 + 30), subtitle, fill="white", font=_font(h // 16), anchor="mm")
    draw.text((12, h - 12), "gtn-demo · synthetic", fill="white", font=_font(h // 24), anchor="ls")
    img.save(path)
    return path


def movie(folder: Path, title: str, colour: str, frames: int = 24) -> Path:
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg isn't on PATH (needed for the demo movies)")
    frames_dir = folder / f"{title}_frames"
    frames_dir.mkdir(exist_ok=True)
    for n in range(frames):
        frame(frames_dir / f"{n:04d}.png", title, f"frame {1001 + n}", colour, size=(640, 360))
    out = folder / f"{title}.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-framerate", "24", "-i", str(frames_dir / "%04d.png")]
        + ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(out)],
        check=True,
    )
    return out


# ---- seed / unseed -------------------------------------------------------------------------------------------------


def seed(sg: Any) -> None:
    made: dict[str, int] = {}
    today = date.today()
    tmp = Path(tempfile.mkdtemp(prefix="gtn-seed-"))
    tasks: dict[tuple[str, str], dict] = {}
    for s, (seq_code, count) in enumerate(SEQUENCES.items()):
        seq = get_or_create(
            sg,
            "Sequence",
            [["code", "is", seq_code]],
            {"code": seq_code, "description": f"{MARK}: synthetic sequence for the workflow demos"},
            made,
        )
        for n in range(count):
            shot_code = f"{seq_code}_{(n + 1) * 10:04d}"
            length = 48 + (s * 4 + n) * 7 % 40
            shot = get_or_create(
                sg,
                "Shot",
                [["code", "is", shot_code], ["sg_sequence", "is", seq]],
                {
                    "code": shot_code,
                    "sg_sequence": {"type": "Sequence", "id": seq["id"]},
                    "sg_cut_in": 1001,
                    "sg_cut_out": 1000 + length,
                    "description": f"{MARK}: synthetic shot",
                },
                made,
            )
            for step_name, step_id in STEPS.items():
                statuses = PLAN[seq_code][step_name]
                status = statuses[n % len(statuses)]
                assigned = step_name == "Comp" or (step_name == "Light" and n % 2 == 0)
                due = today + timedelta(days=(s * 3 + n + list(STEPS).index(step_name) * 2) - 4)
                task = get_or_create(
                    sg,
                    "Task",
                    [["entity", "is", shot], ["step", "is", {"type": "Step", "id": step_id}]],
                    {
                        "content": step_name,
                        "entity": {"type": "Shot", "id": shot["id"]},
                        "step": {"type": "Step", "id": step_id},
                        "sg_status_list": status,
                        "est_in_mins": BID_MINUTES[step_name],
                        "due_date": due.isoformat(),
                        "task_assignees": [ASSIGNEE] if assigned and ASSIGNEE else [],
                    },
                    made,
                )
                tasks[(shot_code, step_name)] = task
                for number, version_status in VERSIONS.get(status, []):
                    version_code = f"{shot_code}_{step_name.lower()}_v{number:03d}"
                    if sg.find_one("Version", in_project([["code", "is", version_code]]), ["code"]):
                        continue
                    version = sg.create(
                        "Version",
                        {
                            "project": PROJECT,
                            "code": version_code,
                            "entity": {"type": "Shot", "id": shot["id"]},
                            "sg_task": {"type": "Task", "id": task["id"]},
                            "sg_status_list": version_status,
                            "description": f"{MARK}: synthetic {step_name.lower()} version",
                            "sg_first_frame": 1001,
                            "sg_last_frame": 1000 + length,
                        },
                    )
                    made["Version"] = made.get("Version", 0) + 1
                    colour = COLOURS[(s * 3 + n + list(STEPS).index(step_name) + number) % len(COLOURS)]
                    thumb = frame(tmp / f"{version_code}.png", shot_code, f"{step_name} v{number:03d}", colour)
                    sg.upload_thumbnail("Version", version["id"], str(thumb))
                    if version_status == "rev":
                        sg.upload("Version", version["id"], str(movie(tmp, version_code, colour)), "sg_uploaded_movie")
                        made["movie"] = made.get("movie", 0) + 1
    for shot_code, step_name, status, text in NOTES:
        task = tasks[(shot_code, step_name)]
        subject = f"{MARK}: {shot_code} {step_name.lower()} - {text[:40]}"
        get_or_create(
            sg,
            "Note",
            [["subject", "is", subject]],
            {
                "subject": subject,
                "content": text,
                "sg_status_list": status,
                "note_links": [task["entity"]] if task.get("entity") else [],
                "tasks": [{"type": "Task", "id": task["id"]}],
            },
            made,
        )
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"seeded project {PROJECT['id']} ({PROJECT_NAME}): made {made or 'nothing new'}")


def demo_records(sg: Any) -> list[tuple[str, int]]:
    seqs = sg.find("Sequence", in_project([["code", "in", list(SEQUENCES)]]), ["code"])
    shots = sg.find("Shot", in_project([["sg_sequence", "in", seqs]]), ["code"]) if seqs else []
    tasks = sg.find("Task", in_project([["entity", "in", shots]]), ["content"]) if shots else []
    versions = sg.find("Version", in_project([["entity", "in", shots]]), ["code"]) if shots else []
    notes = sg.find("Note", in_project([["subject", "starts_with", f"{MARK}:"]]), ["subject"])
    out = []
    for entity_type, rows in (
        ("Note", notes),
        ("Version", versions),
        ("Task", tasks),
        ("Shot", shots),
        ("Sequence", seqs),
    ):
        out += [(entity_type, r["id"]) for r in rows]
    return out


def unseed(sg: Any) -> None:
    records = demo_records(sg)
    counts: dict[str, int] = {}
    for entity_type, entity_id in records:
        sg.delete(entity_type, entity_id)
        counts[entity_type] = counts.get(entity_type, 0) + 1
    print(f"retired in project {PROJECT['id']} ({PROJECT_NAME}): {counts or 'nothing'} (revivable from the trash)")


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in ("seed", "unseed", "status"):
        sys.exit("usage: seed_sandbox.py seed|unseed|status")
    sg = connect()
    action = sys.argv[1]
    if action == "seed":
        seed(sg)
    elif action == "unseed":
        unseed(sg)
    else:
        records = demo_records(sg)
        counts: dict[str, int] = {}
        for entity_type, _ in records:
            counts[entity_type] = counts.get(entity_type, 0) + 1
        print(f"demo data in project {PROJECT['id']} ({PROJECT_NAME}): {counts or 'none'}")


if __name__ == "__main__":
    main()
