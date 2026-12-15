# Client delivery intake

A client sent a turnover: one movie of the edit, a cut list and an EDL. You want each shot in Flow Production Tracking with its cut
in and out, and its piece of the edit attached for the artists. This workflow does that from the delivery folder.

File: `flow_production_tracking/workflows/flow_client_delivery_intake.py`, shown in the editor as **Flow - Client delivery intake**. Tag: writes. Ships on dry run.

## What it's for

Point it at the delivery folder and run. You get:

- one clip per shot, cut frame by frame from `edit_ref.mov`, saved in the project's outputs as
  `<shot>_edit_ref.mp4`;
- the Sequence (reused if it exists) and one Shot per cut list row, with `sg_cut_in`, `sg_cut_out` and the
  description;
- a `<shot>_edit_ref` Version on each shot with its clip in `sg_uploaded_movie`;
- `reports/client_delivery_intake.html`, a table of what went in (or, after a dry run, what would).

### The delivery it expects

```
CLIENT_DELIVERY_20261208/
├── edit_ref.mov    the whole edit, one movie
├── cut_list.csv    shot, sequence, cut_in, cut_out, record_in, record_out, edit_in, edit_out, frames, description
├── edit_ref.edl    the same cuts as a CMX3600 EDL (not read yet)
└── README.txt
```

`edit_in` and `edit_out` are frames in `edit_ref.mov`, counted from 0, both inclusive. `cut_in` and `cut_out` are the
shot's own range (1001...). The kit's `scripts/make_client_delivery.py` makes a synthetic one to test with.

## How the data flows

```
 delivery_folder ─┬─► Cut list path ──► Cut list (LoadText) ──► Rows (CsvToListOfDicts)
                  └─► Edit path ──► Edit reference (LoadVideo)              │ output: one dict per shot
                                          │ video                           │
                                          │            ┌────────────────────┼─────────────────────┐
                                          ▼            ▼                    ▼                     │
   For each shot (ForEach) ── current_item ──► First frame, End frame, Clip name (JsonExtractValue)
          │ exec                                  │ ToInteger / ToText                            │
          └─► Cut the shot (TrimVideo, frame range) ──video_out──► ForEach end ──results──┐       │
                                                                                          │       │
   Rows as JSON ──► Sequence code ──► Create the sequence ──entity──┐                     │       │
        │                              (if_exists = reuse)          ▼                     │       │
        └──► All shot / cut_in / cut_out / description ──► Create the shots ──entities──┐ │       │
        └──► All version ([*].shot + "_edit_ref") ──► Create the versions ◄─────────────┘ │       │
                                                          │ entities                       ▼       │
                                                          └──────────────► Upload the clips ◄──────┘
   Create the shots ──entities──► Flow Report ──► Summary
```

Only the cutting is in the loop. The Flow Production Tracking writes run once each over lists ("one per item"), so each one is a
single node you can read on dry run.

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Sequence | `code` (from the first row's `sequence`) | Create the sequence | The parent sequence, made if missing | Episodic: add `episode` under fields |
| Shot | `code`, `sg_sequence`, `description` | Create the shots | One shot per row | Your site's description field, if it's custom |
| Shot | `sg_cut_in`, `sg_cut_out` | Create the shots | The shot's frame range | Sites with `sg_head_in` / `sg_tail_out` or handles: add them under fields and wire more columns |
| Version | `code` = `<shot>_edit_ref`, `entity`, `description` | Create the versions | Holds the clip | Change the name pattern in All version's path |
| Version | `sg_uploaded_movie` | Upload the clips | The clip, transcoded for review | |
| Version | `sg_status_list` | (Flow Production Tracking's default) | | Add it under fields, e.g. `na`, so edit refs stay out of dailies |
| Cut, CutItem | | | Not used | Flow Production Tracking's Cut entities can hold the edit too; this keeps to Shots and Versions |

## Before you run it

1. Flow Production Tracking secrets in **Settings > API Keys & Secrets**.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Set **delivery_folder** to the folder holding `cut_list.csv` and `edit_ref.mov`.

## What it writes and how to run it safely

| Node | Calls | Max writes | Undo with |
|---|---|---|---|
| Create the sequence | `sg.find` on the code, then `sg.create("Sequence")` if missing | 1 | Update in retire mode |
| Create the shots | `sg.find` on the codes, then `sg.create("Shot")` per new shot | 20 | Retiring the shots (and their versions) |
| Create the versions | `sg.create("Version")` per shot | 20 | Update in retire mode |
| Upload the clips | `sg.upload(..., "sg_uploaded_movie")` per version | 20 | Retiring the versions |

1. Run it as shipped. The clips are cut (locally) and every write node is on **dry run**. Look at the clips, the
   page and each write node's status.
2. Switch the three Create nodes and Upload the clips to **execute** and run again.
3. A turnover over 20 shots needs higher max writes on those nodes, and a Session run limit above 50.

Shots that already exist in the sequence are reused, not duplicated. Versions are always new: running it twice with
execute makes a second set of edit refs.

## How to test it

```bash
make workflows   # makes a 4-shot synthetic delivery, dry run (checks every clip's frame count), execute, checks
                 # cut in/out and the uploaded clips, then retires what it made
```

## Good to know

- Trim Video re-encodes for frame ranges, so each clip has exactly the cut list's frames. The test checks every
  clip, the last shot included.
- The last shot needs a Trim Video that keeps an end at the movie's last frame. Current releases of the standard
  library clamp that end to the probed duration minus 0.1 s, so the edit's final shot comes out 2 or 3 frames short,
  and `make workflows` reports it. `make workflows` uses the standard library checkout in `STANDARD`.
- The EDL isn't read: the cut list carries the same cuts. An EDL parser node would let editorial skip the CSV.
- Clips are named `<shot>_edit_ref.mp4`. The project's file naming may add `_v001`.
