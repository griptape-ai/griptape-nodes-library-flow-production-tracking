# Shot setup

You're a TD setting up a new sequence and want the shots and their standard tasks in Flow Production Tracking without clicking each
one. This workflow takes a sequence code, a list of shots and the pipeline steps, and makes the lot.

File: `flow_production_tracking/workflows/flow_shot_setup.py`, shown in the editor as **Flow - Shot setup**. Tag: writes. Ships on dry run.

## What it's for

Give it `GTN050`, three shot codes and `Animation, Light, Comp`, and you get:

- the Sequence `GTN050`, or the one that's already there;
- one Shot per line, linked to the sequence;
- one Task per step on every shot, named after the step;
- `reports/shot_setup.html`, listing the tasks per shot.

Records that already exist are reused, so running it twice makes nothing new.

## How the data flows

```
 sequence_code ──► Create the sequence ──entity──┐
                   (if_exists = reuse)            ▼
 shot_list ──split──────────────────────► Create the shots ──entities──┐
 (one code per line)                       (one per item, reuse)        │
                                                                        │
 steps ──► Find the steps ──entities──► For each step ──current_item──►│ Create the tasks
           (Step, code in, Shot steps)   (ForEach start)     │          ▼ (one per item over the shots,
                                              │              └► Step code  step = current_item, reuse)
                                              │                             │ entities
                                              └──── ForEach end ◄───────────┘
                                                        │ results (a list per step)
                                                        ▼
                                                   All tasks (FlattenList) ──► Flow Report ──► Summary
```

### Why shots first, then tasks

A Task needs its shot's id in `entity`. Flow Production Tracking's `sg.batch` can't pass the id of a record it creates to a later
request in the same batch, so shots and tasks can't go in one transaction. Here the shots are made by one node and
the tasks by another that runs after it. On dry run the tasks point at *pending* shots, so the whole chain still
previews.

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Sequence | `code`, `description` | Create the sequence | The sequence, made if missing | Episodic: add `episode` under fields and wire an Episode in |
| Shot | `code`, `sg_sequence`, `description` | Create the shots | One shot per line | Add `sg_cut_in`, `sg_cut_out`... and wire lists of the same length |
| Step | `code`, `entity_type` is `Shot` | Find the steps | The pipeline steps by code | Match `short_name` instead of `code`. Asset setup: `entity_type is Asset` |
| Task | `content`, `entity`, `step` | Create the tasks | One task per step per shot | Add `task_assignees`, `due_date`, `est_in_mins` under fields |
| Task | `sg_status_list` | (Flow Production Tracking's default) | New tasks start on the site default | Add it under fields to set another |
| Task template | | | | Set `task_template` on the Shot instead and drop the loop |

## Before you run it

1. Flow Production Tracking secrets in **Settings > API Keys & Secrets**.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Fill **sequence_code**, **shot_list** and **steps**. Put one shot code per line, and Step codes comma separated.

To start from a CSV instead of typed lines, swap shot_list for LoadText, CsvToListOfDicts and a JsonExtractValue with
path `[*].shot`, the way client_delivery_intake does.

## What it writes and how to run it safely

| Node | Call | Max writes | Undo with |
|---|---|---|---|
| Create the sequence | `sg.find` on the code, then `sg.create("Sequence")` if missing | 1 | Update in retire mode |
| Create the shots | `sg.find` on the codes, then `sg.create("Shot")` per missing shot | 20 | Retiring the shots retires their tasks too |
| Create the tasks | per step: `sg.find`, then `sg.create("Task")` per missing task | 20 per step | Update in retire mode |

1. Run it as shipped. All three Create nodes are on **dry run**: they say how many records they'd make and which
   existing ones they'd reuse. The page lists the tasks.
2. Switch the three Create nodes to **execute** and run again.
3. Three shots and three steps make 13 records. The Session's run limit is 50 writes, so raise it for bigger sequences.

## How to test it

```bash
make workflows   # shot_setup: dry run, execute 1 sequence + 3 shots + 9 tasks, run again (nothing new), retire them
```

The test uses `gtn-test-wf-<tag>` codes, so it never touches the demo sequences.

## Good to know

- A step code that isn't a Shot step on your site is skipped: Find the steps returns fewer steps. Check its count.
  If none match, it stops the run.
- Reuse matches on the name and on every link in the data (`sg_sequence`, `entity`, `step`), within the project.
- The loop is a ForEach start and end pair. The nodes between them run once per step.
