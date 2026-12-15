"""Build the seven Flow Production Tracking workflows and save them into workflows/ (`make build-workflows`).

    UV_PROJECT_ENVIRONMENT=.venv-workflows env -u VIRTUAL_ENV uv run --python 3.12 \\
        --with <standard library checkout> python scripts/build_workflows.py [name ...]

Each workflow is built through engine requests, the way the editor builds one, then saved by the engine, so the files
are exactly what Save writes. The build runs WITHOUT Flow Production Tracking secrets: no node loads a schema, so the saved files hold
no site names, ids or field lists, only settings. Session's project is left empty for you to pick.

Every write node is saved on dry run, with max writes set to what its job needs. Every stage has a Note on the canvas
saying what it does and what to change. The header's description is set after saving.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import gtn_canvas  # noqa: E402

TMP = gtn_canvas.isolate("flow-build-")
for _key in ("SHOTGRID_URL", "SHOTGRID_SCRIPT_NAME", "SHOTGRID_API_KEY"):
    __import__("os").environ.pop(_key, None)

from gtn_canvas import STD, Canvas  # noqa: E402

OUT = gtn_canvas.ROOT / "flow_production_tracking" / "workflows"
COL = 560  # column width on the canvas
NOTE_Y = -420

#: File and display names are prefixed (flow_my_day.py, "Flow - My day"): the engine keys workflows by name, so another
#: tracker library's workflows of the same name can sit beside these.
TITLES = {
    "my_day": "My day",
    "morning_status": "Morning status",
    "publish_render": "Publish a render",
    "dailies_playlist": "Dailies playlist",
    "shot_setup": "Shot setup",
    "ask_tracker": "Ask the tracker",
    "client_delivery_intake": "Client delivery intake",
}


def file_stem(name: str) -> str:
    return f"flow_{name}"


def display_name(name: str) -> str:
    return f"Flow - {TITLES[name]}"


DESCRIPTIONS: dict[str, str] = {}
BUILDERS: dict[str, Callable[[Canvas], None]] = {}


def workflow(name: str, description: str) -> Callable[[Callable[[Canvas], None]], Callable[[Canvas], None]]:
    def register(fn: Callable[[Canvas], None]) -> Callable[[Canvas], None]:
        DESCRIPTIONS[name] = description
        BUILDERS[name] = fn
        return fn

    return register


def session(c: Canvas, x: float = 0, y: float = 0) -> str:
    name = c.node("FlowSession", "Flow Session", x, y)
    c.tooltip(
        name,
        "project",
        "Pick your project: press Load entity types to list the site's projects. The demo data lives in Griptape.",
    )
    return name


def text_input(c: Canvas, name: str, value: str, x: float, y: float, tooltip: str, height: int = 160) -> str:
    made = c.node("TextInput", name, x, y, library=STD, width=420, height=height, text=value)
    c.tooltip(made, "text", tooltip)
    return made


def markdown_display(c: Canvas, name: str, x: float, y: float) -> str:
    return c.node("DisplayTextAsMarkdown", name, x, y, library=STD, width=640, height=520)


SESSION_NOTE = """
## 1. Connect

**Flow Session** connects with the site's script key from Settings > API Keys & Secrets (SHOTGRID_URL,
SHOTGRID_SCRIPT_NAME, SHOTGRID_API_KEY).

Change: pick your **project**. Press **Load entity types** to list the projects. Every Flow node reads from and
writes to this project only.
"""


# ---- A1 my day -------------------------------------------------------------------------------------------------------


@workflow(
    "my_day",
    "My day (Flow Production Tracking): an artist's open tasks with their latest version, thumbnail and open notes, as an HTML page "
    "and a markdown table. Read-only.",
)
def my_day(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# My day

Your open Flow Production Tracking tasks, newest version and open notes beside each, on one page you can keep open all day.

Read-only: nothing here writes to Flow Production Tracking. Set **artist**, pick the project on **Flow Session**, and run.
The page is saved to `reports/my_day.html` in the project's outputs.

Docs: `docs/workflows/my_day.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 320,
        width=980,
        height=280,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Who",
        """
## 2. Who

**artist** is a HumanUser's name as Flow Production Tracking shows it. **Find the artist** looks them up (`HumanUser`, `name is`)
and stops the run if nobody has that name (fail if empty).

Change: type your own name (it starts empty, so the run stops at Find the artist until you do). To use a login instead, set Find the artist's match_field to `login`.
""",
        -COL,
        NOTE_Y + 520,
    )
    artist = text_input(
        c,
        "artist",
        "",
        -COL,
        900,
        "The artist's name exactly as Flow Production Tracking shows it (HumanUser name).",
        height=140,
    )
    who = c.node(
        "FlowFind",
        "Find the artist",
        COL,
        700,
        entity_type="HumanUser",
        fields=["name", "login"],
        project_only=False,
        first_only=True,
        match_field="name",
        match_operator="is",
        fail_if_empty=True,
    )
    c.wire(s, "sg", who, "sg")
    c.wire(artist, "text", who, "match")
    c.note(
        "Step 3 Tasks",
        """
## 3. Open tasks

**Find open tasks**: Tasks whose `task_assignees` include the artist and whose `sg_status_list` isn't `fin` or `na`,
soonest due first. It also fetches the shot's sequence (`entity.Shot.sg_sequence`).

Change: the statuses that count as done (the filters), or add `Group` assignments with another Find.
""",
        2 * COL,
        NOTE_Y,
    )
    tasks = c.node(
        "FlowFind",
        "Find open tasks",
        2 * COL,
        0,
        entity_type="Task",
        fields=["content", "entity", "step", "sg_status_list", "due_date", "est_in_mins", "entity.Shot.sg_sequence"],
        filters=[["sg_status_list", "not_in", ["fin", "na"]]],
        match_field="task_assignees",
        match_operator="in",
    )
    c.order_rows(tasks, ["due_date asc"])
    c.wire(s, "sg", tasks, "sg")
    c.wire(who, "entity", tasks, "match")
    c.tooltip(tasks, "filters", "Open means: status not fin (Final) and not na. Add your site's own done statuses.")
    c.note(
        "Step 4 Versions",
        """
## 4. Latest version per task

**Latest version per task**: Versions whose `sg_task` is one of the tasks, newest first, keeping one per task
(one_per = latest). Its **matched** output is the tasks with their latest Version attached (`Version.code`,
`Version.image`).

Change: link versions by `entity` instead if your site doesn't fill `sg_task`.
""",
        3 * COL,
        NOTE_Y,
    )
    versions = c.node(
        "FlowFind",
        "Latest version per task",
        3 * COL,
        0,
        entity_type="Version",
        fields=["code", "image", "sg_status_list", "created_at"],
        match_field="sg_task",
        match_operator="in",
        one_per="latest",
    )
    c.wire(s, "sg", versions, "sg")
    c.wire(tasks, "entities", versions, "match")
    c.note(
        "Step 5 Notes",
        """
## 5. Open notes

**Open notes per task**: Notes linked to each task (`tasks`) whose status isn't `clsd`. Flow Production Tracking's read and
unread flags belong to each person, and a script can't see them, so this counts open notes instead.

Its **matched** output adds `Note_count` to each task.
""",
        4 * COL,
        NOTE_Y,
    )
    notes = c.node(
        "FlowFind",
        "Open notes per task",
        4 * COL,
        0,
        entity_type="Note",
        fields=["subject", "sg_status_list"],
        filters=[["sg_status_list", "is_not", "clsd"]],
        match_field="tasks",
        match_operator="in",
    )
    c.wire(s, "sg", notes, "sg")
    c.wire(versions, "matched", notes, "match")
    c.note(
        "Step 6 Report",
        """
## 6. The page

**Flow Report** writes `reports/my_day.html`: a table with each version's thumbnail embedded (Flow Production Tracking's
thumbnail links expire, so the page keeps its own copy), the status coloured by state, and the hold list.

Change: **columns** (any field from the Finds, or `Version.<field>`), **state_map** for your site's statuses.
""",
        5 * COL,
        NOTE_Y,
    )
    report = c.node(
        "FlowReport",
        "Flow Report",
        5 * COL,
        0,
        title="My day",
        subtitle="Your open tasks, latest version and open notes.",
        layout="table",
        columns=[
            "entity",
            "content",
            "sg_status_list",
            "due_date",
            "entity.Shot.sg_sequence",
            "Version.code",
            "Version.sg_status_list",
            "Note_count",
        ],
        thumbnail_field="Version.image",
        file_name="my_day",
    )
    c.wire(notes, "matched", report, "entities")
    shown = markdown_display(c, "Summary", 6 * COL, 0)
    c.wire(report, "markdown", shown, "text")


# ---- P1 morning status -----------------------------------------------------------------------------------------------

SUMMARY_PROMPT = """You are a VFX production coordinator writing the morning status for the producer.

From the task facts below, write 3 to 5 short bullet points:
- which sequences are moving and which are stuck,
- what is waiting in review,
- what is on hold, by shot and task,
- what changed since yesterday, if anything.

Use only these facts. Don't invent shots, people or reasons. Plain markdown bullets, no headings, no preamble."""


@workflow(
    "morning_status",
    "Morning status (Flow Production Tracking): tasks by state per sequence, what's on hold and what changed since yesterday, with a "
    "short summary written by an agent from that data, as an HTML page. Read-only.",
)
def morning_status(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Morning status

A producer's start-of-day page: every task in the project counted by state per sequence, the hold list, what changed
in the last day, and a short summary an agent writes from those counts.

Read-only. Pick the project on **Flow Session** and run. The page is `reports/morning_status.html` in the
project's outputs. The agent only sees the facts the first report computes, never Flow Production Tracking itself.

Docs: `docs/workflows/morning_status.md` in the Flow Production Tracking library.
""",
        0,
        NOTE_Y - 340,
        width=1100,
        height=300,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Tasks",
        """
## 2. Every task

**Find tasks**: all Tasks in the project with their status, step, assignees, due date, `updated_at`, and the shot's
sequence (`entity.Shot.sg_sequence`).

Change: add a filter to skip asset tasks (`entity` `type_is` `Shot`), or use `entity.Shot.sg_sequence.Sequence.episode`
style paths for episodic shows.
""",
        COL,
        NOTE_Y,
    )
    tasks = c.node(
        "FlowFind",
        "Find tasks",
        COL,
        0,
        entity_type="Task",
        fields=[
            "content",
            "entity",
            "step",
            "sg_status_list",
            "task_assignees",
            "due_date",
            "updated_at",
            "entity.Shot.sg_sequence",
        ],
    )
    c.wire(s, "sg", tasks, "sg")
    c.note(
        "Step 3 Facts",
        """
## 3. The facts

**Status facts** (a Flow Report with no file name) counts the tasks by state per sequence, lists the holds and
the tasks updated in the last day. It writes no page: its markdown is what the agent reads.

Change: **group_by** (step, task_assignees...), **state_map** for your statuses, **recent_hours**.
""",
        2 * COL,
        NOTE_Y,
    )
    facts = c.node(
        "FlowReport",
        "Status facts",
        2 * COL,
        0,
        title="Task facts",
        layout="status by group",
        group_by="entity.Shot.sg_sequence",
        recent_field="updated_at",
        recent_hours=24,
        file_name="",
    )
    c.wire(tasks, "entities", facts, "entities")
    c.note(
        "Step 4 Summary",
        """
## 4. The summary

**Write the summary** (Agent, default Griptape Cloud model) turns the facts into a few bullets. The prompt is on the
node: edit it to change the tone or what to call out.

The agent can't reach Flow Production Tracking and writes nothing.
""",
        3 * COL,
        NOTE_Y,
    )
    agent = c.node("Agent", "Write the summary", 3 * COL, 0, library=STD, width=520, height=640, prompt=SUMMARY_PROMPT)
    c.wire(facts, "markdown", agent, "additional_context")
    c.note(
        "Step 5 Page",
        """
## 5. The page

**Flow Report** writes `reports/morning_status.html`: tiles, the summary, a status bar per sequence, the hold
list and what changed in the last day.

Change: **title**, **group_by** (keep it the same as Status facts), **file_name**.
""",
        4 * COL,
        NOTE_Y,
    )
    report = c.node(
        "FlowReport",
        "Flow Report",
        4 * COL,
        0,
        title="Morning status",
        subtitle="Tasks by state per sequence, what's on hold and what moved since yesterday.",
        layout="status by group",
        group_by="entity.Shot.sg_sequence",
        recent_field="updated_at",
        recent_hours=24,
        file_name="morning_status",
    )
    c.wire(tasks, "entities", report, "entities")
    c.wire(agent, "output", report, "summary")
    shown = markdown_display(c, "Summary", 5 * COL, 0)
    c.wire(report, "markdown", shown, "text")


# ---- T2 publish a render --------------------------------------------------------------------------------------------


@workflow(
    "publish_render",
    "Publish a render (Flow Production Tracking): a movie becomes a Version on its shot and task, with the movie and a thumbnail "
    "uploaded and the task set to pending review. Ships on dry run.",
)
def publish_render(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Publish a render

Turn a rendered movie into a Version on its shot and task: the movie is uploaded for review, its last frame becomes
the thumbnail, and the task goes to **rev** (Pending Review).

It writes to Flow Production Tracking, so every write node ships on **dry run**. Run it once and read each node's status and calls.
Then switch **Create the version**, both **Upload** nodes and **Set the task to rev** to **execute**, and run again.

Docs: `docs/workflows/publish_render.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 360,
        width=1100,
        height=320,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Inputs",
        """
## 2. What to publish

- **render_file**: the movie, a full path (`.mov` or `.mp4`).
- **shot_code**: the Shot's code, e.g. `GTN010_0010`.
- **task_name**: the Task's name on that shot, e.g. `Comp`.
- **version_name**: the new Version's code.
- **description**: what changed, shown in review.
""",
        -COL,
        NOTE_Y + 520,
        height=260,
    )
    render = text_input(c, "render_file", "", -COL, 820, "Full path of the rendered movie to publish.", height=120)
    shot_code = text_input(c, "shot_code", "GTN010_0010", -COL, 980, "The Shot's code (Shot.code).", height=110)
    task_name = text_input(
        c, "task_name", "Comp", -COL, 1130, "The Task's name on that shot (Task.content).", height=110
    )
    version_name = text_input(
        c, "version_name", "GTN010_0010_comp_v003", -COL, 1280, "The new Version's code (Version.code).", height=110
    )
    description = text_input(
        c, "description", "New comp: matte edges fixed.", -COL, 1430, "What changed, for the reviewer.", height=130
    )
    c.note(
        "Step 3 Find",
        """
## 3. Find the shot and task

**Find the shot**: `Shot` where `code is <shot_code>`. **Find the task**: `Task` where `entity is <that shot>` and
`content is <task_name>`. Both only read, and stop the run if nothing matches (fail if empty), so nothing is
written against a missing shot.

Change: match on `sg_sequence` too if shot codes repeat across sequences on your site.
""",
        COL,
        NOTE_Y + 520,
    )
    shot = c.node(
        "FlowFind",
        "Find the shot",
        COL,
        820,
        entity_type="Shot",
        fields=["code", "sg_sequence"],
        first_only=True,
        match_field="code",
        match_operator="is",
        fail_if_empty=True,
    )
    c.wire(s, "sg", shot, "sg")
    c.wire(shot_code, "text", shot, "match")
    task = c.node(
        "FlowFind",
        "Find the task",
        COL,
        1300,
        entity_type="Task",
        fields=["content", "sg_status_list", "step"],
        first_only=True,
        match_field="entity",
        match_operator="is",
        match_field_2="content",
        match_operator_2="is",
        fail_if_empty=True,
    )
    c.wire(s, "sg", task, "sg")
    c.wire(shot, "entity", task, "match")
    c.wire(task_name, "text", task, "match_2")
    c.note(
        "Step 4 Version",
        """
## 4. Create the version (dry run)

**Create the version**: `sg.create("Version", ...)` with `code`, `entity` (the shot), `sg_task`, `description` and
`sg_status_list` = `rev`. Max writes 1.

On dry run it outputs a *pending* Version, so the uploads after it can dry-run too.
Change: add fields under **fields** (e.g. `sg_path_to_movie`, `sg_first_frame`).
""",
        2 * COL,
        NOTE_Y,
    )
    version = c.node(
        "FlowCreate",
        "Create the version",
        2 * COL,
        0,
        entity_type="Version",
        fields=["code", "entity", "sg_task", "description", "sg_status_list"],
        sg_status_list="rev",
        return_fields=["code", "entity", "sg_task", "sg_status_list"],
        max_writes=1,
    )
    c.wire(s, "sg", version, "sg")
    c.wire(version_name, "text", version, "code")
    c.wire(shot, "entity", version, "entity__value")
    c.wire(task, "entity", version, "sg_task")
    c.wire(description, "text", version, "description")
    c.tooltip(version, "sg_status_list", "The new Version's status: rev is Pending Review on a default site.")
    c.note(
        "Step 5 Upload",
        """
## 5. Upload the movie and thumbnail (dry run)

**Upload the movie**: `sg.upload` into `sg_uploaded_movie`, so Flow Production Tracking transcodes it for review.
**Last frame** grabs the movie's last frame, and **Upload the thumbnail** sends it with `sg.upload_thumbnail`.

Both wait for the Version: on execute they run after Create the version.
""",
        3 * COL,
        NOTE_Y,
    )
    movie = c.node(
        "FlowFiles",
        "Upload the movie",
        3 * COL,
        0,
        field_name="sg_uploaded_movie",
        max_writes=1,
    )
    c.wire(s, "sg", movie, "sg")
    c.wire(version, "entity", movie, "entity")
    c.wire(render, "text", movie, "file")
    load = c.node("LoadVideo", "Render", 2 * COL, 820, library=STD, width=420, height=360)
    c.wire(render, "text", load, "video")
    last = c.node("ExtractLastFrame", "Last frame", 3 * COL, 820, library=STD, width=420, height=420)
    c.wire(load, "video", last, "video")
    thumb = c.node(
        "FlowFiles",
        "Upload the thumbnail",
        4 * COL,
        820,
        field_name="image",
        max_writes=1,
    )
    c.wire(s, "sg", thumb, "sg")
    c.wire(version, "entity", thumb, "entity")
    c.wire(last, "last_frame_image", thumb, "file")
    c.note(
        "Step 6 Task",
        """
## 6. Set the task to rev (dry run)

**Set the task to rev**: `sg.update("Task", id, {"sg_status_list": "rev"})`. The dry run shows the old status
beside the new one, and `old_values` holds it so you can put it back.

Change: the status code, if your site calls Pending Review something else.
""",
        4 * COL,
        NOTE_Y,
    )
    update = c.node(
        "FlowUpdate",
        "Set the task to rev",
        4 * COL,
        0,
        entity_type="Task",
        fields=["sg_status_list"],
        sg_status_list="rev",
        max_writes=1,
    )
    c.wire(s, "sg", update, "sg")
    c.wire(task, "entity", update, "entity")


# ---- P3 dailies playlist ---------------------------------------------------------------------------------------------


@workflow(
    "dailies_playlist",
    "Dailies playlist (Flow Production Tracking): Versions pending review since a date, collected into a new Playlist in submission "
    "order. Ships on dry run.",
)
def dailies_playlist(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Dailies playlist

Every Version waiting for review since the last dailies, in one new Playlist, oldest submission first, so the
session plays in the order work came in.

It writes to Flow Production Tracking, so **Create the playlist** and **Add the versions in order** ship on **dry run**. Run, read
their status and the list of versions, then switch both to **execute** and run again.

Docs: `docs/workflows/dailies_playlist.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 340,
        width=1100,
        height=300,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Inputs",
        """
## 2. Which dailies

- **since**: the date of the last dailies, `YYYY-MM-DD` (or `YYYY-MM-DD HH:MM`, UTC). Versions created after it count.
- **playlist_name**: the new Playlist's code.
""",
        -COL,
        NOTE_Y + 520,
        height=200,
    )
    since = text_input(c, "since", "2026-12-01", -COL, 760, "Versions created after this date (UTC) are collected.")
    name = text_input(c, "playlist_name", "GTN dailies", -COL, 960, "The new Playlist's code (Playlist.code).")
    c.note(
        "Step 3 Versions",
        """
## 3. Versions pending review

**Versions pending review**: `Version` where `sg_status_list is rev` and `created_at greater_than <since>`, oldest
first (`created_at asc`). That order is the playlist's order.

Change: the status (your site's pending-review code), or add a filter on `entity.Shot.sg_sequence`.
""",
        COL,
        NOTE_Y,
    )
    versions = c.node(
        "FlowFind",
        "Versions pending review",
        COL,
        0,
        entity_type="Version",
        fields=["code", "entity", "sg_task", "sg_status_list", "created_at", "user"],
        filters=[["sg_status_list", "is", "rev"]],
        match_field="created_at",
        match_operator="greater_than",
    )
    c.order_rows(versions, ["created_at asc"])
    c.wire(s, "sg", versions, "sg")
    c.wire(since, "text", versions, "match")
    c.note(
        "Step 4 Playlist",
        """
## 4. Create the playlist (dry run)

**Create the playlist**: `sg.create("Playlist", {"code": <playlist_name>, ...})`. Max writes 1.

**Add the versions in order**: `sg.update` on the Playlist's `versions`, then one `sg.batch` that sets each
PlaylistVersionConnection's `sg_sort_order`, because Flow Production Tracking doesn't keep the order you add them in. Max writes 41:
one update and up to 40 versions.
""",
        2 * COL,
        NOTE_Y,
    )
    playlist = c.node(
        "FlowCreate",
        "Create the playlist",
        2 * COL,
        0,
        entity_type="Playlist",
        fields=["code", "description"],
        description="Versions pending review, in submission order. Made by the dailies_playlist workflow.",
        return_fields=["code"],
        max_writes=1,
    )
    c.wire(s, "sg", playlist, "sg")
    c.wire(name, "text", playlist, "code")
    add = c.node(
        "FlowUpdate",
        "Add the versions in order",
        3 * COL,
        0,
        entity_type="Playlist",
        fields=["versions"],
        max_writes=41,
    )
    c.wire(s, "sg", add, "sg")
    c.wire(playlist, "entity", add, "entity")
    c.wire(versions, "entities", add, "versions")
    c.note(
        "Step 5 List",
        """
## 5. The list

**Flow Report** writes `reports/dailies_playlist.html`: the versions in playlist order, to send to the
supervisor before the session.
""",
        3 * COL,
        NOTE_Y + 760,
        height=180,
    )
    report = c.node(
        "FlowReport",
        "Flow Report",
        4 * COL,
        0,
        title="Dailies",
        subtitle="Versions pending review, in playlist order.",
        layout="table",
        columns=["code", "entity", "sg_task", "user", "created_at", "sg_status_list"],
        hold_list=False,
        file_name="dailies_playlist",
    )
    c.wire(versions, "entities", report, "entities")
    shown = markdown_display(c, "Summary", 5 * COL, 0)
    c.wire(report, "markdown", shown, "text")


# ---- T1 shot setup ---------------------------------------------------------------------------------------------------


@workflow(
    "shot_setup",
    "Shot setup (Flow Production Tracking): a sequence (made if missing), its shots from a list, and one task per pipeline step on "
    "every shot. Shots first, then tasks. Ships on dry run.",
)
def shot_setup(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Shot setup

Set up a sequence from a short list: the Sequence (reused if it exists), one Shot per line, and one Task per pipeline
step on every shot.

It writes to Flow Production Tracking, so the three Create nodes ship on **dry run**. Run, read what each would make, then switch
all three to **execute** and run again. Records that already exist are reused, so running it twice makes nothing new.

Docs: `docs/workflows/shot_setup.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 340,
        width=1100,
        height=300,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Inputs",
        """
## 2. What to set up

- **sequence_code**: the Sequence's code.
- **shot_list**: one shot code per line.
- **steps**: pipeline Step codes, comma separated (`Animation, Light, Comp`). They must be Shot steps on your site.
""",
        -COL,
        NOTE_Y + 520,
        height=200,
    )
    seq_code = text_input(c, "sequence_code", "GTN050", -COL, 760, "The Sequence's code (Sequence.code).", height=110)
    shot_list = text_input(
        c,
        "shot_list",
        "GTN050_0010\nGTN050_0020\nGTN050_0030",
        -COL,
        910,
        "One shot code per line (Shot.code).",
        height=180,
    )
    c.set(shot_list, "split_text", True)
    steps = text_input(
        c,
        "steps",
        "Animation, Light, Comp",
        -COL,
        1130,
        "Pipeline Step codes, comma separated (Step.code).",
        height=110,
    )
    c.note(
        "Step 3 Sequence and shots",
        """
## 3. Sequence, then shots (dry run)

**Create the sequence** (if_exists = reuse) finds a Sequence with that code or makes one.
**Create the shots** makes one Shot per line (one per item), linked by `sg_sequence`, reusing any that exist.

Shots must exist before their tasks: `sg.batch` can't pass a new shot's id to a task in the same batch. So tasks are
made by a separate node that runs after this one.
""",
        COL,
        NOTE_Y,
    )
    seq = c.node(
        "FlowCreate",
        "Create the sequence",
        COL,
        0,
        entity_type="Sequence",
        fields=["code", "description"],
        description="Made by the shot_setup workflow.",
        if_exists="reuse",
        max_writes=1,
    )
    c.wire(s, "sg", seq, "sg")
    c.wire(seq_code, "text", seq, "code")
    shots = c.node(
        "FlowCreate",
        "Create the shots",
        2 * COL,
        0,
        entity_type="Shot",
        fields=["code", "sg_sequence", "description"],
        description="Made by the shot_setup workflow.",
        return_fields=["code", "sg_sequence"],
        one_per_item=True,
        if_exists="reuse",
        max_writes=20,
    )
    c.wire(s, "sg", shots, "sg")
    c.wire(shot_list, "output_split", shots, "code")
    c.wire(seq, "entity", shots, "sg_sequence")
    c.note(
        "Step 4 Steps",
        """
## 4. The pipeline steps

**Find the steps**: `Step` where `code in <steps>` and `entity_type is Shot`. Steps belong to the site, not the
project, so project_only is off.

Change: match on `short_name` instead of `code` if that's what your team types.
""",
        COL,
        NOTE_Y + 760,
        height=200,
    )
    found_steps = c.node(
        "FlowFind",
        "Find the steps",
        COL,
        1000,
        entity_type="Step",
        fields=["code", "short_name"],
        filters=[["entity_type", "is", "Shot"]],
        project_only=False,
        match_field="code",
        match_operator="in",
        fail_if_empty=True,
    )
    c.wire(s, "sg", found_steps, "sg")
    c.wire(steps, "text", found_steps, "match")
    c.note(
        "Step 5 Tasks",
        """
## 5. One task per step on every shot (dry run)

**For each step** loops over the steps. Inside, **Create the tasks** makes one Task per shot for that step
(`content` = the step's code, `entity` = the shot, `step` = the step), reusing tasks that exist. Max writes 20 per
step.

The loop is a ForEach start and end pair: the nodes between them run once per step.
""",
        3 * COL,
        NOTE_Y + 760,
        height=260,
    )
    start, end = c.foreach("For each step", 3 * COL, 1000, 5 * COL, 1000)
    c.wire(found_steps, "entities", start, "items")
    step_name = c.node("JsonExtractValue", "Step code", 3 * COL + 60, 1500, library=STD, path="code")
    c.wire(start, "current_item", step_name, "json")
    tasks = c.node(
        "FlowCreate",
        "Create the tasks",
        4 * COL,
        1000,
        entity_type="Task",
        fields=["content", "entity", "step"],
        return_fields=["content", "entity", "step", "sg_status_list"],
        one_per_item=True,
        if_exists="reuse",
        max_writes=20,
    )
    c.wire(s, "sg", tasks, "sg")
    c.wire(shots, "entities", tasks, "entity__value")
    c.wire(start, "current_item", tasks, "step")
    c.wire(step_name, "output", tasks, "content")
    c.wire(start, "exec_out", tasks, "exec_in")
    c.wire(tasks, "exec_out", end, "add_item")
    c.wire(tasks, "entities", end, "new_item_to_add")
    flat = c.node("FlattenList", "All tasks", 6 * COL, 1000, library=STD)
    c.wire(end, "results", flat, "items")
    report = c.node(
        "FlowReport",
        "Flow Report",
        7 * COL,
        1000,
        title="Shot setup",
        subtitle="The tasks this run made or reused, per shot.",
        layout="table",
        columns=["entity", "content", "step", "sg_status_list"],
        hold_list=False,
        file_name="shot_setup",
    )
    c.wire(flat, "output", report, "entities")
    shown = markdown_display(c, "Summary", 8 * COL, 1000)
    c.wire(report, "markdown", shown, "text")


# ---- G1 ask the tracker ----------------------------------------------------------------------------------------------

FILTER_PROMPT = """You turn a question about a Flow Production Tracking project into ONE Flow Production Tracking find call.

The fields of the entity types you may use are listed below (code | data type | label | values or links).
Pick the entity type that answers the question and write sg.find filters for it.

Reply with JSON only, no code fences, no commentary:
{"entity_type": "Task", "filters": [["field", "operator", value], ...], "fields": ["field", ...]}

Rules:
- Use only field codes from the lists. Dot paths into linked entities are allowed, e.g. "entity.Shot.code".
- Operators: is, is_not, in, not_in, contains, not_contains, starts_with, greater_than, less_than,
  in_last ([number, "DAY"]), type_is, name_contains.
- Status fields take codes (ip, rev, fin, hld...), not labels.
- Never add a project filter: the find node adds it.
- "fields" lists what you need to answer: names, statuses, links, dates."""

ANSWER_PROMPT = """Answer the question from the Flow Production Tracking records below and nothing else.

Be short and specific: name the shots, tasks or versions. If the records don't answer it, say what you found
instead. Plain markdown, a short list is fine."""


@workflow(
    "ask_tracker",
    "Ask the tracker (Flow Production Tracking): a plain-words question answered from Flow Production Tracking. An agent writes the sg.find filters "
    "from the schema, the Find node checks and runs them, and a second agent answers from the records. Read-only.",
)
def ask_tracker(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Ask the tracker

Ask a question in plain words ("Which comp tasks are on hold?") and get an answer from Flow Production Tracking. An agent writes the
`sg.find` filters, the Find node checks them against the schema and runs them, and a second agent answers from the
records it got back.

Read-only. The agents never touch Flow Production Tracking themselves: they only write text that the Find node validates.

Docs: `docs/workflows/ask_tracker.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 340,
        width=1100,
        height=300,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    question = text_input(
        c, "question", "Which Comp tasks are on hold, and on which shots?", -COL, 760, "Your question, in plain words."
    )
    c.note(
        "Step 2 Schema",
        """
## 2. What the agent may ask for

Three Finds in **schema** mode read the fields of `Shot`, `Task` and `Version` (`schema_field_read`) and output
them as a short text table (**field_list**). **All the fields** joins them for the agent.

Change: the entity types (add `Note`, `Asset`, a custom entity) by adding a schema Find and an input on All the fields.
""",
        COL,
        NOTE_Y,
    )
    lists = []
    for i, entity_type in enumerate(("Shot", "Task", "Version")):
        node = c.node("FlowFind", f"{entity_type} fields", COL, i * 520, mode="schema", entity_type=entity_type)
        c.wire(s, "sg", node, "sg")
        lists.append(node)
    merged = c.node("MergeTexts", "All the fields", 2 * COL, 0, library=STD, merge_string="\\n\\n")
    for i, node in enumerate(lists):
        c.wire(node, "field_list", merged, f"input_{i + 1}")
    c.note(
        "Step 3 Filters",
        """
## 3. The agent writes the filters

**Filter instructions** is the agent's brief, visible and editable. **Brief and fields** adds the field lists to it.
**Write the filters** (Agent) gets the question as its prompt and replies with JSON: the entity type, the filters
and the fields. Three **JsonExtractValue** nodes pull them out.
""",
        2 * COL,
        NOTE_Y + 760,
        height=220,
    )
    brief = c.node(
        "TextInput", "Filter instructions", 2 * COL, 1000, library=STD, width=520, height=520, text=FILTER_PROMPT
    )
    context = c.node("MergeTexts", "Brief and fields", 3 * COL, 1000, library=STD, merge_string="\\n\\n")
    c.wire(brief, "text", context, "input_1")
    c.wire(merged, "output", context, "input_2")
    writer = c.node("Agent", "Write the filters", 4 * COL, 1000, library=STD, width=520, height=600)
    c.wire(question, "text", writer, "prompt")
    c.wire(context, "output", writer, "additional_context")
    extracted = {}
    for i, key in enumerate(("entity_type", "filters", "fields")):
        extracted[key] = c.node("JsonExtractValue", f"Get {key}", 5 * COL, 1000 + i * 260, library=STD, path=key)
        c.wire(writer, "output", extracted[key], "json")
    c.note(
        "Step 4 Find",
        """
## 4. Find checks and runs them

**Find what was asked** takes the entity type, filters and fields on wires. Wired filters are checked like typed ones:
known field codes (the schema Finds loaded them), operators that fit each field's type, values in the right shape.
A bad filter stops the run with the reason, and nothing is sent. Limit 200 records.
""",
        6 * COL,
        NOTE_Y + 760,
        height=220,
    )
    find = c.node("FlowFind", "Find what was asked", 6 * COL, 1000, limit=200)
    c.wire(s, "sg", find, "sg")
    c.wire(extracted["entity_type"], "output", find, "entity_type")
    c.wire(extracted["filters"], "output", find, "filters")
    c.wire(extracted["fields"], "output", find, "fields")
    c.note(
        "Step 5 Answer",
        """
## 5. The answer

**Records as text** turns the records into text, **Answer brief** adds the instructions, and **Answer** (Agent) replies
to the question from those records only. The answer shows in **Answer shown**.
""",
        7 * COL,
        NOTE_Y + 760,
        height=200,
    )
    records = c.node("ToText", "Records as text", 7 * COL, 1000, library=STD)
    c.wire(find, "entities", records, "from")
    answer_brief = c.node(
        "TextInput", "Answer brief", 7 * COL, 1300, library=STD, width=460, height=260, text=ANSWER_PROMPT
    )
    answer_context = c.node("MergeTexts", "Answer context", 8 * COL, 1000, library=STD, merge_string="\\n\\n")
    c.wire(answer_brief, "text", answer_context, "input_1")
    c.wire(records, "output", answer_context, "input_2")
    answer = c.node("Agent", "Answer", 9 * COL, 1000, library=STD, width=520, height=600)
    c.wire(question, "text", answer, "prompt")
    c.wire(answer_context, "output", answer, "additional_context")
    shown = markdown_display(c, "Answer shown", 10 * COL, 1000)
    c.wire(answer, "output", shown, "text")


# ---- client delivery intake ---------------------------------------------------------------------------------------


@workflow(
    "client_delivery_intake",
    "Client delivery intake (Flow Production Tracking): a delivery folder's cut list becomes shots with cut in and out under the "
    "sequence, each with an edit-reference clip cut frame-exactly from edit_ref.mov and uploaded as a Version. "
    "Ships on dry run.",
)
def client_delivery_intake(c: Canvas) -> None:
    c.note(
        "About this workflow",
        """
# Client delivery intake

A client sent a turnover: `edit_ref.mov` (the whole edit), `cut_list.csv` (one row per shot) and an EDL. This
workflow cuts each shot's clip out of the edit by its frame range, makes the Shot with its cut in and out under the
sequence, makes a `<shot>_edit_ref` Version and uploads the clip to it, then writes a report of what went in.

It writes to Flow Production Tracking, so the three Create nodes and the upload ship on **dry run**. The clips are cut on every run
(locally, nothing is sent). Read the dry run and the report, then switch the write nodes to **execute** and run again.

Docs: `docs/workflows/client_delivery_intake.md` in the Flow Production Tracking library.
""",
        -COL,
        NOTE_Y - 380,
        width=1200,
        height=340,
    )
    c.note("Step 1 Connect", SESSION_NOTE, 0, NOTE_Y)
    s = session(c, 0, 0)
    c.note(
        "Step 2 Delivery",
        """
## 2. The delivery

**delivery_folder**: the folder holding `cut_list.csv` and `edit_ref.mov`. **Cut list path** and **Edit path** add
the file names. **Cut list** loads the CSV and **Rows** turns it into one dict per shot: `shot`, `sequence`,
`cut_in`, `cut_out`, `edit_in`, `edit_out`, `frames`, `description`.

Change: the file names, if your client names them differently.
""",
        -COL,
        NOTE_Y + 520,
        height=260,
    )
    folder = text_input(
        c, "delivery_folder", "", -COL, 820, "The delivery folder: it holds cut_list.csv and edit_ref.mov.", height=110
    )
    csv_path = c.node("MergeTexts", "Cut list path", 0, 820, library=STD, merge_string="/", input_2="cut_list.csv")
    c.wire(folder, "text", csv_path, "input_1")
    mov_path = c.node("MergeTexts", "Edit path", 0, 1200, library=STD, merge_string="/", input_2="edit_ref.mov")
    c.wire(folder, "text", mov_path, "input_1")
    csv_text = c.node("LoadText", "Cut list", COL, 820, library=STD)
    c.wire(csv_path, "output", csv_text, "path")
    rows = c.node("CsvToListOfDicts", "Rows", 2 * COL, 820, library=STD)
    c.wire(csv_text, "output", rows, "csv")
    edit = c.node("LoadVideo", "Edit reference", COL, 1200, library=STD, width=420, height=360)
    c.wire(mov_path, "output", edit, "video")
    c.note(
        "Step 3 Cut",
        """
## 3. Cut each shot's clip (local, every run)

**For each shot** loops over the rows. Inside, **First frame** (`to_number(edit_in)`) and **End frame**
(`edit_out + 1`, because Trim Video's end frame is exclusive), turned into whole numbers, feed **Cut the shot** (Trim
Video, frame range: it re-encodes, so the cut is frame-exact). **Clip name** names each file `<shot>_edit_ref.mp4`.

Edit frames count from 0 at the first frame of `edit_ref.mov`.
""",
        3 * COL,
        NOTE_Y + 520,
        height=260,
    )
    start, end = c.foreach("For each shot", 3 * COL, 820, 6 * COL, 820)
    c.wire(rows, "output", start, "items")
    first = c.node("JsonExtractValue", "First frame", 3 * COL, 1320, library=STD, path="to_number(edit_in)")
    last = c.node("JsonExtractValue", "End frame", 3 * COL, 1580, library=STD, path="sum([to_number(edit_out), `1`])")
    clip_name = c.node(
        "JsonExtractValue", "Clip name", 3 * COL, 1840, library=STD, path="join('', [shot, '_edit_ref.mp4'])"
    )
    for node in (first, last, clip_name):
        c.wire(start, "current_item", node, "json")
    first_int = c.node("ToInteger", "First frame number", 4 * COL - 120, 1320, library=STD)
    last_int = c.node("ToInteger", "End frame number", 4 * COL - 120, 1580, library=STD)
    clip_text = c.node("ToText", "Clip file name", 4 * COL - 120, 1840, library=STD)
    c.wire(first, "output", first_int, "from")
    c.wire(last, "output", last_int, "from")
    c.wire(clip_name, "output", clip_text, "from")
    trim = c.node(
        "TrimVideo", "Cut the shot", 4 * COL + 300, 820, library=STD, width=460, height=640, trim_by="frame range"
    )
    c.wire(edit, "video", trim, "video")
    c.wire(first_int, "output", trim, "start_frame")
    c.wire(last_int, "output", trim, "end_frame")
    c.wire(clip_text, "output", trim, "output_file")
    c.wire(start, "exec_out", trim, "exec_in")
    c.wire(trim, "exec_out", end, "add_item")
    c.wire(trim, "video_out", end, "new_item_to_add")
    c.note(
        "Step 4 Shots",
        """
## 4. Sequence and shots (dry run)

**Sequence code** reads the first row's `sequence`. **Create the sequence** reuses it or makes it.
**Create the shots** makes one Shot per row (one per item): `code`, `sg_sequence`, `sg_cut_in`, `sg_cut_out`,
`description`, reusing shots that already exist in that sequence. The lists come from **JsonExtractValue** nodes
(`[*].shot`, `[*].cut_in`...).
""",
        COL,
        NOTE_Y + 1760,
        height=240,
    )
    rows_json = c.node("ToJson", "Rows as JSON", 2 * COL, 1800, library=STD)
    c.wire(rows, "output", rows_json, "from")
    seq_code = c.node("JsonExtractValue", "Sequence code", 2 * COL, 2100, library=STD, path="[0].sequence")
    c.wire(rows_json, "output", seq_code, "json")
    seq = c.node(
        "FlowCreate",
        "Create the sequence",
        3 * COL,
        2100,
        entity_type="Sequence",
        fields=["code", "description"],
        description="Made by the client_delivery_intake workflow.",
        if_exists="reuse",
        max_writes=1,
    )
    c.wire(s, "sg", seq, "sg")
    c.wire(seq_code, "output", seq, "code")
    columns = {}
    for i, (key, path) in enumerate(
        (
            ("shot", "[*].shot"),
            ("cut_in", "[*].cut_in"),
            ("cut_out", "[*].cut_out"),
            ("description", "[*].description"),
            ("version", "[*].join('', [shot, '_edit_ref'])"),
        )
    ):
        columns[key] = c.node("JsonExtractValue", f"All {key}", 2 * COL, 2400 + i * 240, library=STD, path=path)
        c.wire(rows_json, "output", columns[key], "json")
    shots = c.node(
        "FlowCreate",
        "Create the shots",
        4 * COL,
        2100,
        entity_type="Shot",
        fields=["code", "sg_sequence", "sg_cut_in", "sg_cut_out", "description"],
        return_fields=["code", "sg_sequence", "sg_cut_in", "sg_cut_out", "description"],
        one_per_item=True,
        if_exists="reuse",
        max_writes=20,
    )
    c.wire(s, "sg", shots, "sg")
    c.wire(seq, "entity", shots, "sg_sequence")
    c.wire(columns["shot"], "output", shots, "code")
    c.wire(columns["cut_in"], "output", shots, "sg_cut_in")
    c.wire(columns["cut_out"], "output", shots, "sg_cut_out")
    c.wire(columns["description"], "output", shots, "description")
    c.note(
        "Step 5 Versions",
        """
## 5. Edit-ref versions and their clips (dry run)

**Create the versions** makes `<shot>_edit_ref` on each shot (one per item). **Upload the clips** sends each clip
into its Version's `sg_uploaded_movie`, in the same order as the rows.

Max writes 20 on each node: raise them for bigger turnovers.
""",
        5 * COL,
        NOTE_Y + 1760,
        height=220,
    )
    versions = c.node(
        "FlowCreate",
        "Create the versions",
        5 * COL,
        2100,
        entity_type="Version",
        fields=["code", "entity", "description"],
        description="Edit reference from the client delivery.",
        return_fields=["code", "entity"],
        one_per_item=True,
        max_writes=20,
    )
    c.wire(s, "sg", versions, "sg")
    c.wire(columns["version"], "output", versions, "code")
    c.wire(shots, "entities", versions, "entity__value")
    upload = c.node(
        "FlowFiles",
        "Upload the clips",
        6 * COL,
        2100,
        field_name="sg_uploaded_movie",
        one_per_item=True,
        max_writes=20,
    )
    c.wire(s, "sg", upload, "sg")
    c.wire(versions, "entities", upload, "entity")
    c.wire(end, "results", upload, "file")
    c.note(
        "Step 6 Report",
        """
## 6. What went in

**Flow Report** writes `reports/client_delivery_intake.html`: each shot with its cut in, cut out and description.
After a dry run it lists what *would* be made.
""",
        7 * COL,
        NOTE_Y + 1760,
        height=180,
    )
    report = c.node(
        "FlowReport",
        "Flow Report",
        7 * COL,
        2100,
        title="Client delivery intake",
        subtitle="Shots from the cut list, with cut in and out.",
        layout="table",
        status_field="",
        columns=["code", "sg_sequence", "sg_cut_in", "sg_cut_out", "description"],
        hold_list=False,
        file_name="client_delivery_intake",
    )
    c.wire(shots, "entities", report, "entities")
    shown = markdown_display(c, "Summary", 8 * COL, 2100)
    c.wire(report, "markdown", shown, "text")


# ---- main ----------------------------------------------------------------------------------------------------------


def set_header(path: Path, name: str, description: str) -> None:
    text = path.read_text(encoding="utf-8")
    header_end = text.index("# ///", text.index("[tool.griptape-nodes]"))
    head, rest = text[:header_end], text[header_end:]
    head = re.sub(r"^# description = .*\n", "", head, flags=re.M)
    head = re.sub(r"^# (is_template|is_griptape_provided) = .*\n", "", head, flags=re.M)
    head = re.sub(r'^# name = ".*"\n', f'# name = "{name}"\n', head, count=1, flags=re.M)
    safe = description.replace("\\", "\\\\").replace('"', '\\"')
    head = re.sub(
        r'^(# name = ".*"\n)',
        lambda m: m.group(1) + f'# description = "{safe}"\n# is_griptape_provided = true\n# is_template = true\n',
        head,
        count=1,
        flags=re.M,
    )
    path.write_text(head + rest, encoding="utf-8")


def main() -> None:
    names = sys.argv[1:] or list(BUILDERS)
    unknown = [n for n in names if n not in BUILDERS]
    if unknown:
        sys.exit(f"unknown workflow(s) {unknown}; have {list(BUILDERS)}")
    OUT.mkdir(exist_ok=True)
    failed = False
    for name in names:
        # One engine per workflow: a fresh process keeps node names and state from leaking between them.
        if len(names) > 1:
            result = subprocess.run([sys.executable, __file__, name], check=False)
            failed |= result.returncode != 0
            continue
        eng = gtn_canvas.engine()
        canvas = Canvas(eng, name)
        BUILDERS[name](canvas)
        saved = canvas.save(file_stem(name))
        if canvas.problems:
            print(f"FAIL {name}:\n  " + "\n  ".join(canvas.problems))
            sys.exit(1)
        target = OUT / f"{file_stem(name)}.py"
        shutil.copyfile(saved, target)
        set_header(target, display_name(name), DESCRIPTIONS[name])
        print(f"built {target.relative_to(gtn_canvas.ROOT)}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
