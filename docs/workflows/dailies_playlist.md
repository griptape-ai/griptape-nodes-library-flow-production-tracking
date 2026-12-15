# Dailies playlist

You run dailies and want every version waiting for review in one playlist, in the order the work came in. This
workflow finds those versions, makes the Playlist and adds them in submission order.

File: `flow_production_tracking/workflows/flow_dailies_playlist.py`, shown in the editor as **Flow - Dailies playlist**. Tag: writes. Ships on dry run.

## What it's for

Before the session, set the date of the last dailies and a name, and run it. You get:

- a new Playlist holding every Version with status `rev` created since that date, oldest first;
- `reports/dailies_playlist.html`, the same list as a page to send to the supervisor.

## How the data flows

```
 since ──────────► Versions pending review          (Version, sg_status_list is rev,
                   created_at greater_than <since>,  order created_at asc)
                        │ entities
                        ├──────────────────────────────────────────┐
                        ▼                                          ▼
 playlist_name ──► Create the playlist ──entity──► Add the versions in order     Flow Report
                   (Playlist: code, description)   (Update: versions, then        (dailies_playlist.html)
                                                    sg_sort_order in one sg.batch)       │ markdown
                                                                                         ▼
                                                                                   Summary
```

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Version | `sg_status_list` is `rev` | Versions pending review, filters | Waiting for review | Your site's pending-review code |
| Version | `created_at` greater than since | Versions pending review, match_field | New since the last dailies | A date like `2026-12-07` is read as midnight UTC. Use `updated_at` to include re-submitted versions |
| Version | `created_at asc` | Versions pending review, order | The playlist's order | `entity.Shot.code asc` to play in shot order |
| Version | `code`, `entity`, `sg_task`, `user` | Versions pending review, fields | Columns on the page | Any Version field |
| Playlist | `code`, `description` | Create the playlist | The new playlist | Add `sg_date_and_time` or other fields under fields |
| Playlist | `versions` | Add the versions in order | Puts the versions in it | |
| PlaylistVersionConnection | `sg_sort_order` | Add the versions in order | Flow Production Tracking doesn't keep the order versions are added in, so the node sets it | Nothing to change: it follows the wired order |
| Sequence or department | | Versions pending review | | Add a filter such as `entity.Shot.sg_sequence` or `sg_task.Task.step` for per-department dailies |

## Before you run it

1. Flow Production Tracking secrets in **Settings > API Keys & Secrets**.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Set **since** (`YYYY-MM-DD`, or `YYYY-MM-DD HH:MM` in UTC) and **playlist_name**.

## What it writes and how to run it safely

| Node | Calls | Max writes | Undo with |
|---|---|---|---|
| Create the playlist | `sg.create("Playlist", ...)` | 1 | Update in retire mode on the Playlist |
| Add the versions in order | `sg.update` on `versions`, then one `sg.batch` updating each connection's `sg_sort_order` | 41 (1 + up to 40 versions) | Retiring the Playlist |

1. Run it as shipped, on **dry run**. Check the list on the page, and the calls in the Update's status panel: they end with "plays in this
   order: ...".
2. Switch both write nodes to **execute** and run again.
3. More than 40 versions? Raise max writes on Add the versions in order. The Session's run limit (50) applies too.

## How to test it

```bash
make seed        # demo versions pending review in the sandbox project
make workflows   # dailies_playlist: dry run, execute, checks the order by sg_sort_order, retires the playlist
```

## Good to know

- On dry run, Add the versions in order works on the *pending* Playlist from Create. It runs for real only after
  Create has executed.
- The order step costs one write per version. The dry run counts them, and max writes includes them.
- Running it again with the same inputs reuses the Playlist it made. Change the name, or turn on **write again**,
  for a new one.
