# Publish a render

You're a TD or an artist with a rendered movie, and it needs to go up for review. This workflow makes the Version on
the right shot and task, uploads the movie and a thumbnail, and sets the task to Pending Review.

File: `flow_production_tracking/workflows/flow_publish_render.py`, shown in the editor as **Flow - Publish a render**. Tag: writes. Ships on dry run.

## What it's for

One run takes you from a movie on disk to a reviewable Version:

1. the Version, linked to its shot and task, with your description and status `rev`;
2. the movie in `sg_uploaded_movie`, so Flow Production Tracking transcodes it for the review player;
3. the movie's last frame as the Version's thumbnail;
4. the task's status set to `rev`.

## How the data flows

```
 shot_code ──► Find the shot ──entity─────────────┬──────────────┐
               Shot, code is                       │              │
 task_name ──► Find the task ◄── entity is ────────┘              │
               Task, entity is + content is                       │
                  │ entity                                        │
                  ├──────────────────────────────► Set the task to rev   (Update, sg_status_list = rev)
                  ▼                                               ▼
 version_name, description ──► Create the version ◄── entity ─────┘
                               (Version: code, entity, sg_task, description, sg_status_list = rev)
                                     │ entity (pending on dry run)
                       ┌─────────────┴──────────────┐
                       ▼                            ▼
 render_file ──► Upload the movie        Upload the thumbnail ◄── Last frame ◄── Render (LoadVideo)
                 (sg_uploaded_movie)     (image)                                   ▲
                                                                     render_file ──┘
```

Every Flow node also takes **Flow Session**'s `sg` wire, left out above.

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Shot | `code` | Find the shot, match_field | Finds the shot by its code | Shot codes repeat across sequences? Use match_field_2 on `sg_sequence.Sequence.code` |
| Task | `entity`, `content` | Find the task, match_field and match_field_2 | The task on that shot with that name | Match on `step.Step.code` instead of `content` if task names vary |
| Version | `code`, `entity`, `sg_task`, `description` | Create the version, values | The Version and its links | Add fields under fields (e.g. `sg_path_to_movie`, `sg_first_frame`, `sg_last_frame`) |
| Version | `sg_status_list` = `rev` | Create the version, values | The Version waits for review | Your site's pending-review code |
| Version | `sg_uploaded_movie` | Upload the movie, field_name | The review media Flow Production Tracking transcodes | Another url field if your site uses one |
| Version | `image` | Upload the thumbnail, field_name | The thumbnail | Remove the Last frame and thumbnail nodes to let Flow Production Tracking make one from the movie |
| Task | `sg_status_list` = `rev` | Set the task to rev, values | The task waits for review | Your site's code. Remove the node to leave tasks alone |
| Episodes or custom hierarchy | | Find the shot | | Point Find the shot at `Episode` or a custom entity and link the Version's `entity` to it |

## Before you run it

1. Flow Production Tracking secrets in **Settings > API Keys & Secrets**. Optionally `SHOTGRID_WRITE_PROJECTS` to list the projects
   writes may go to.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Fill the five inputs: **render_file** (full path), **shot_code**, **task_name**, **version_name**,
   **description**.

## What it writes and how to run it safely

| Node | Call | Max writes | Undo with |
|---|---|---|---|
| Create the version | `sg.create("Version", ...)` | 1 | Update in retire mode on the Version |
| Upload the movie | `sg.upload(..., "sg_uploaded_movie")` | 1 | Retiring the Version |
| Upload the thumbnail | `sg.upload_thumbnail` | 1 | Can't be undone; the old image is saved to `flow_downloads/replaced_thumbnails` first |
| Set the task to rev | `sg.update("Task", ...)` | 1 | Update with the old value from `old_values` |

To run it:

1. Run it as shipped. Every write node is on **dry run**: read each one's status. Create says what it would make, the
   uploads say "after Create the version", and the Update shows the task's old status and the new one.
2. Switch the four write nodes to **execute** and run again.
3. Each write is in the change record, `tracker_changes/<date>-<run>.jsonl` in the project's outputs.

Running it again with the same inputs reuses the Version it made instead of making another. Turn on
**write again** on Create the version to make a second one.

## How to test it

```bash
make seed        # demo shots and tasks in the sandbox project
make workflows   # publish_render: dry run, then execute on GTN010_0010 Comp, checks, cleanup
```

The test makes a one-second movie, publishes it as `gtn-test-wf-<tag>_comp_v001`, checks the links, the movie and the
task status, then retires the Version and puts the task's status back.

## Good to know

- If the shot or task isn't found, its Find stops the run ("No Shot matched"), so nothing is written. That's the
  Finds' **fail if empty** setting.
- Uploads wait for Create: on execute they run after it, because they need the new Version's id.
- Flow Production Tracking transcodes the movie after upload. It can take a minute before it plays in review.
