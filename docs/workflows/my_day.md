# My day

You're an artist and want one page with your open tasks, the latest version on each, and how many open notes are
waiting. This workflow builds that page from Flow Production Tracking and never writes anything back.

File: `flow_production_tracking/workflows/flow_my_day.py`, shown in the editor as **Flow - My day**. Tag: read-only.

## What it's for

Open it in the morning, set your name, run it. You get:

- `reports/my_day.html` in the project's outputs: a table of your open tasks, soonest due first, with the latest
  version's thumbnail, the task status coloured by state, and a hold list;
- the same table as markdown in the **Summary** node on the canvas.

The page works offline and can be emailed. Thumbnails are embedded in it, because Flow Production Tracking's thumbnail links expire.

## How the data flows

```
 artist (TextInput) ──► Find the artist ──entity──┐
                        HumanUser, name is         │
                                                   ▼
 Flow Session ──sg──► Find open tasks ◄── match
          │               Task, task_assignees in, status not in [fin, na]
          │                    │ entities
          │                    ▼
          ├──sg──► Latest version per task       (Version, sg_task in, one_per = latest)
          │                    │ matched: each task + task["Version"]
          │                    ▼
          └──sg──► Open notes per task           (Note, tasks in, status is_not clsd)
                               │ matched: each task + Version + Note_count
                               ▼
                         Flow Report ──markdown──► Summary (DisplayTextAsMarkdown)
                               │
                               └──► reports/my_day.html
```

Each arrow is a wire. `matched` is Find's join output: the records wired into `match`, with what this Find
found for each one attached under its entity type.

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| HumanUser | `name` | Find the artist | Turns the name you type into the user record | Set match_field to `login` to type a login instead |
| Task | `task_assignees` | Find open tasks, match_field | Your tasks | Tasks assigned to a Group need another Find on `Group` |
| Task | `sg_status_list` not in `fin`, `na` | Find open tasks, filters | Only open work | Add your site's own done codes (`cmpt`, `omt`...) to the filter |
| Task | `content`, `entity`, `step`, `due_date`, `est_in_mins` | Find open tasks, fields | Columns on the page | Add any Task field to fields, then to the Report's columns |
| Task | `entity.Shot.sg_sequence` | Find open tasks, fields | The shot's sequence | Episodic shows: `entity.Shot.sg_sequence.Sequence.episode`. Asset tasks leave it empty |
| Version | `sg_task` | Latest version per task, match_field | Links versions to tasks | If your site doesn't fill `sg_task`, match `entity` against the tasks' shots instead |
| Version | `created_at` (newest first) | Latest version per task | Picks the latest | Set an order row (e.g. `id desc`) if "latest" means something else |
| Version | `code`, `image`, `sg_status_list` | Latest version per task, fields | Version name, thumbnail, status | `image` is the thumbnail the page embeds |
| Note | `tasks` | Open notes per task, match_field | Notes on each task | Use `note_links` to count notes on the shot instead |
| Note | `sg_status_list` is_not `clsd` | Open notes per task, filters | Counts open notes | Remove the filter to count every note |
| Status codes | `fin`, `ip`, `rev`, `wtg`, `rdy`, `hld`... | Flow Report, state_map | Colours and order on the page | Add custom codes to state_map: `{"pndng": "review"}` |

Flow Production Tracking's read and unread flags belong to each person, and a script key can't see them. So the page counts open
notes, not unread ones.

## Before you run it

1. Add the Flow Production Tracking secrets in **Settings > API Keys & Secrets**: `SHOTGRID_URL`, `SHOTGRID_SCRIPT_NAME`,
   `SHOTGRID_API_KEY`.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Type your name in **artist**, exactly as Flow Production Tracking shows it.

## What it writes and how to run it safely

Nothing in Flow Production Tracking. Every node is a read: Session and four Finds. The only file it writes is the page, in the
project's outputs at `reports/my_day.html`. You can run it unattended, on a schedule or from a launcher.

## How to test it

`make seed` puts demo tasks in the sandbox project, assigned to the HumanUser in `FLOW_TEST_ASSIGNEE_ID`. Then:

```bash
make workflows   # runs all seven; my_day checks tasks, versions, notes, embedded thumbnails and no change record
```

To try it by hand, open it in the editor, pick your sandbox project, set artist to that person's name, and run.

## Good to know

- An artist with nothing assigned gets an empty page. A name Flow Production Tracking doesn't know stops the run at Find the artist
  ("No HumanUser matched").
- Thumbnails that haven't finished processing on Flow Production Tracking show as empty cells.
- The Finds aren't loaded when the workflow opens. Press **Load from Flow** on one to get field lists in its
  dropdowns. It runs the same either way.
