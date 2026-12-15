# Morning status

You're a producer and want the state of the project before the morning meeting. This workflow counts every task by
state per sequence and lists what's on hold and what changed in the last day. An agent writes a few bullets from those
numbers. It never writes to Flow Production Tracking.

File: `flow_production_tracking/workflows/flow_morning_status.py`, shown in the editor as **Flow - Morning status**. Tags: read-only, agent.

## What it's for

Run it once a day. You get `reports/morning_status.html` in the project's outputs:

- tiles with the task count and how many are in progress, in review, on hold and done;
- the agent's summary;
- one stacked status bar per sequence;
- the hold list, and the tasks updated in the last day.

The summary also shows in the **Summary** node on the canvas.

## How the data flows

```
 Flow Session ──sg──► Find tasks ──entities──┬──────────────────────────────┐
                          Task, every one         │                              │
                                                  ▼                              ▼
                                           Status facts                   Flow Report
                                           (Report, no file)              (morning_status.html)
                                                  │ markdown                     ▲   │
                                                  ▼                              │   │ markdown
                                           Write the summary ──output──► summary     ▼
                                           (Agent)                             Summary (DisplayTextAsMarkdown)
```

Two Report nodes, on purpose. **Status facts** computes the counts and writes no page: its markdown is the agent's
input. The second Report takes the agent's summary. One Report can't do both, because it would need its own output
as an input.

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Task | every Task in the project | Find tasks | The whole picture | Add a filter `entity` `type_is` `Shot` to leave asset tasks out |
| Task | `entity.Shot.sg_sequence` | Find tasks, fields; both Reports, group_by | Groups by sequence | Episodes: group by `entity.Shot.sg_sequence.Sequence.episode`. By department: group by `step` |
| Task | `sg_status_list` | Both Reports, status_field | Counts and colours by state | Another status field: change status_field on both Reports |
| Task | `updated_at` | Both Reports, recent_field | "Updated in the last 24 hours" | recent_hours (24) sets the window. It counts any change, not only status changes |
| Task | `content`, `entity`, `step`, `task_assignees`, `due_date` | Find tasks, fields | Names and details in the lists | Add fields as needed |
| Status codes | `fin`, `ip`, `rev`, `wtg`, `rdy`, `hld`, `blk`, `na`... | Both Reports, state_map | Maps codes to done, active, review, waiting, hold | Put your site's codes in state_map on both Reports. Unlisted codes count as waiting |

The agent sees only the facts text, never Flow Production Tracking. It can't invent records it wasn't given, though it can still
word things loosely. The page shows the real counts beside its summary.

## Before you run it

1. Add the Flow Production Tracking secrets (`SHOTGRID_URL`, `SHOTGRID_SCRIPT_NAME`, `SHOTGRID_API_KEY`) and a Griptape Cloud key
   (`GT_CLOUD_API_KEY`) in **Settings > API Keys & Secrets**.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Optional: edit the prompt on **Write the summary** to change the tone or what it calls out.

## What it writes and how to run it safely

Nothing in Flow Production Tracking. It reads the project's tasks once and writes the page to `reports/morning_status.html`. The
agent call goes to the model on the Agent node (Griptape Cloud by default), with the facts text only.

## How to test it

With the demo data in the sandbox project (`make seed`):

```bash
make workflows   # morning_status checks the per-sequence counts, the agent's summary and the page
```

By hand: open it in the editor, pick your sandbox project, run, and open the page from the Report's html_file.

## Good to know

- "Updated in the last 24 hours" uses `updated_at`, so a note or a thumbnail change counts too. For status changes only,
  Flow Production Tracking's `EventLogEntry` would be the source. No node reads it yet.
- Big projects: Find tasks reads every task. Add filters (a sequence, a step) if it's slow.
- The facts table uses the five state names. The page shows Flow Production Tracking's own status labels beside the colours.
