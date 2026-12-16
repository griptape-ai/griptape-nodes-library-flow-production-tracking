# Autodesk Flow Production Tracking Nodes

Griptape Nodes for Autodesk Flow Production Tracking (formerly ShotGrid). Six nodes call its Python API
(`shotgun_api3`) in its own terms: entity types, field codes, `sg.find` filters, retire and revive, and `sg.batch`.
A seventh, Flow Report, turns records into an HTML page. Seven ready-made [workflows](#workflows) use them.

Every write node starts on **dry run**. It shows the exact calls it would make and writes nothing until you switch it
to **execute**.

## Quick start

1. Add the secrets in **Settings > API Keys & Secrets**: `SHOTGRID_URL` (e.g.
   `https://your-company.shotgrid.autodesk.com`), `SHOTGRID_SCRIPT_NAME` and `SHOTGRID_API_KEY`, the script name and
   key from **Admin > Scripts** on your site.
1. Optionally set `SHOTGRID_WRITE_PROJECTS` (comma-separated project names or ids). Writes outside those projects are
   refused.
1. Add the library (see [Installation](#installation)).
1. Add **Flow Session**, press **Load entity types**, and pick a project.
1. Wire Session's `sg` output into every other Flow node.

## What each node does

Each node, or each mode of a node, is one API call. The status panel shows the outcome, then the exact calls the node made or would make.

| Node | Mode | Call |
|---|---|---|
| Flow Session | | `Shotgun(url, script_name=, api_key=)` |
| Flow Find | find | `sg.find`, or `sg.find_one` with **first only** |
| | schema | `sg.schema_field_read` |
| Flow Create | | `sg.create` |
| Flow Update | update | `sg.update` |
| | retire | `sg.delete` |
| | revive | `sg.revive` |
| Flow Batch | | `sg.batch` |
| Flow Files | upload | `sg.upload`, or `sg.upload_thumbnail` for an `image` field |
| | download | `sg.download_attachment` |
| Flow Report | | none: it shapes records it's given into a page |

### Flow Session

Session connects with the site's script key and picks the project.

- **Load entity types** lists the site's active projects, plus the project's entity types with their display names. `CustomEntity01` shows as "Set (CustomEntity01)".
- `writes allowed in` shows where writes may go: the session's project, narrowed by `SHOTGRID_WRITE_PROJECTS` if set.
- `run limit` (default 50) caps how many writes all nodes together make in one run.
- The `sg` output holds the site, the project and the run. It never holds a secret.

### Flow Find

Find returns records of one entity type. Datetime fields come out as ISO 8601 text in UTC (`2026-08-01T12:00:00Z`), so records save with a workflow and pass through any node.

- **Load from Flow** reads the type's fields with `schema_field_read`. Until you load, field codes aren't checked.
- `filters` is the list `sg.find` takes: `[[field, operator, value], ...]`. Build it in the filter widget, or wire in a list. Either way it's checked before the call.
- `project_only` (on by default) adds `["project", "is", <session project>]`.
- `fields`, `order`, `limit`, `retired_only` and `first only` map straight to the `sg.find` arguments. `offset` skips records first: it becomes sg.find's `page` when it's a multiple of `limit`.
- `filter_operator` any applies to your filters only. The project and match filters always apply.
- Schema mode returns `schema_field_read` for the whole type or one `field`, and `field_list`: the fields as a short text table for an agent's prompt.

#### Wire a filter value in: match

`match`, `match_field` and `match_operator` add one filter whose value comes in on a wire: the Tasks from another Find, a shot code from a text input, a date. `match_2`, `match_field_2` and `match_operator_2`, in the collapsed **More matching** group, add a second one.

- `in` takes a list (entities, or text split on commas and new lines). `is`, `greater_than` and the rest take one value.
- A date like `2026-12-07` on a `date_time` field is sent as `2026-12-07T00:00:00Z`.
- With `is` or `in`, the `matched` output is each wired record with what was found for it attached: `task["Version"]` and `task["Version_count"]`.
- `one_per` latest keeps one record per wired record, the first in the Find's order (newest created first unless you set an order). That's "the latest Version per Task" in one call.

### Flow Create

Create makes records with `sg.create`.

- Pick fields in `fields`. Each one adds its own input under **values**. The type's mandatory fields are always picked.
- The session's project goes into `project` unless you set it.
- A field whose code clashes with one of the node's own pins gets a `__value` suffix. For example, Version's `entity` field becomes `entity__value`.
- `if_exists` reuse looks for a record with the same name, in the project, with the same links (e.g. the same `sg_sequence`). It outputs that record instead of making another, in one `sg.find`. The dry run says what it reuses.
- On dry run, the pending records carry the values they'll have, so a Report after Create can show them.
- A run loads the type's schema if nobody pressed Load, so numbers typed as text go as numbers.

### Flow Update

Update changes, retires or revives records.

- Before writing, it reads the old values of every record in one `sg.find`. The dry run shows old -> new.
- Multi-entity fields get a `<field>__mode` input: add, remove or set. On set, the dry run lists the links it removes.
- `old_values` outputs what was there before, so you can wire it back in to undo.
- Playlist `versions` keep the order you wire them in. The site doesn't, so the node sets each PlaylistVersionConnection's `sg_sort_order` in one `sg.batch` after the update. Those count against max writes.

### Flow Batch

Batch sends the `requests` of Create and Update nodes set to **batch** in one transaction. Everything lands or nothing does.

Add one `requests` row per node you wire in. A request that needs a record another node hasn't made yet is refused, because `sg.batch` can't pass ids between requests.

### Flow Files

Files uploads into a `url` or `image` field, or as an attachment with `(attachment)`. Uploads come out on `attachments`, and the first one on `attachment`. Downloads are saved into the project's outputs, under `flow_downloads`, and come out of `file`.

Uploading to `image` replaces the thumbnail, which the API can't undo. Execute saves the old image first.

### Flow Report

Report writes records as one HTML page in the project's outputs, at `reports/<file_name>.html`, and outputs a short markdown version. It never calls the site.

- `layout`: table, status by group (one stacked bar per `group_by` value), or both.
- `group_by`, `columns` and `thumbnail_field` take field codes, dot paths (`entity.Shot.sg_sequence`) or keys a Find's `matched` output added (`Version.code`, `Note_count`).
- Add ` as Label` to `group_by` or a column to name it on the page: `entity.Shot.sg_sequence as Sequence`, `Version.code as Latest version`.
- `state_map` maps each status code to one of five states: done, active, review, waiting, hold. The page colours by state and shows the site's own label beside it.
- Thumbnails are downloaded and embedded, because the site's thumbnail links expire. The page works offline.
- `hold_list` lists records in the hold state. `recent_field` and `recent_hours` (default 24) add "updated in the last N hours".
- An empty `file_name` writes no page: the markdown alone can feed an agent.
- `related` and `related_key` join other records onto the rows. With Versions in `related` and `related_key` = `sg_task`, each Task row gets the first Version that points at it, readable as `related.code` or `related.image`.
- The optional `sg` input only names the session's project on the page.
- `noun` names what a row is (shot, task), and `tiles` replaces the status tiles with your own list of `{label, value}`, e.g. from an Execute Python node.

## How writes are kept safe

These rules apply to every write node on execute:

1. A list wired into a single-value input is an error. Turn on **one per item** to make one write per item.
1. `max writes` (default 10) stops a node before it writes more. The Session's `run limit` caps the whole run.
1. Writes are refused outside the session's project and outside `SHOTGRID_WRITE_PROJECTS`.
1. A node on execute refuses a pending entity: the record a node on dry run or batch "will make". The error names the node to execute first.
1. Running again with the same inputs reuses what was made. Turn on **write again** to write anyway.

Each run that writes leaves a change record in the project outputs at `tracker_changes/<date>-<run>.jsonl`. A "planned" line goes in before each call, then "done" or "failed".

## Workflows

Seven workflows ship in `flow_production_tracking/workflows/` and show in the editor's templates. The files are `flow_<name>.py` and show as **Flow - My day** and so on. Each has Notes on the canvas for every stage, and a doc in [docs/workflows](docs/workflows/README.md) with a diagram, the fields it uses and how to adapt it.

| Workflow | What you get | Writes |
|---|---|---|
| [my_day](docs/workflows/my_day.md) | An artist's open tasks, latest version and thumbnail, open notes | No |
| [morning_status](docs/workflows/morning_status.md) | Tasks by state per sequence, holds, recent changes, an agent's summary | No |
| [publish_render](docs/workflows/publish_render.md) | A movie becomes a Version with movie and thumbnail, task set to rev | Yes |
| [dailies_playlist](docs/workflows/dailies_playlist.md) | Versions pending review in a new Playlist, in submission order | Yes |
| [shot_setup](docs/workflows/shot_setup.md) | A sequence, its shots, one task per step | Yes |
| [ask_tracker](docs/workflows/ask_tracker.md) | A question in plain words, answered from the site | No |
| [client_delivery_intake](docs/workflows/client_delivery_intake.md) | Shots from a client's cut list, each with its edit-reference clip | Yes |

Workflows that write ship on dry run. Run once, read each write node, then switch them to execute.

## Develop and test

```bash
make install/dev      # dev tools and the engine into .venv
make check            # format, lint, types (pyright), spelling, changelog: what CI runs
make test             # unit tests against a fake Shotgun, then the FilterBuilder widget tests (needs Chrome)
make test/unit        # unit tests only
make build-workflows  # rebuild flow_production_tracking/workflows/*.py from scripts/build_workflows.py
```

These talk to a real site. They read credentials from `~/.config/griptape_nodes/.env` and write only in a sandbox
project you name with `FLOW_TEST_PROJECT` (its name) and `FLOW_TEST_PROJECT_ID` (its id):

```bash
make test/live        # live tests; every record is named gtn-test-... and retired at the end
make e2e              # a real in-process engine: builds flows, dry run, execute, save and reopen
make seed             # demo data for the workflows (FLOW_TEST_ASSIGNEE_ID: who gets some demo tasks)
make workflows        # every workflow headless: dry run, execute, checks, cleanup (FLOW_TEST_ARTIST for My day)
make unseed           # retire the demo data
```

`make workflows` and `make build-workflows` need a checkout of the standard library (`STANDARD=...`, default
`../griptape-nodes-library-standard`), and run in their own Python 3.12 env, `.venv-workflows`.

## Good to know

- `flow_production_tracking/flow_tracking/_kit` is shared tracker code (the write guard, change records, dynamic
  parameters, filter checks, the dashboard), vendored into this library as a private subpackage. See its README.
- `flow_production_tracking/widgets/FilterBuilder` is the filter widget Flow Find uses.
- Schema loads are cached in `~/.cache/griptape-nodes-flow-production-tracking`. Set `FLOW_NODES_CACHE_DIR` to change
  that.

## Installation

To add this library to your Griptape Nodes installation:

1. **Download the library** to your machine. We recommend creating a folder called `libraries` in your workspace (for example: `~/Documents/GriptapeNodes/libraries`). Then download the library to that location:

   **Option A: Download ZIP**

   - In GitHub, click the Green **Code** button and choose [Download zip](https://github.com/griptape-ai/griptape-nodes-library-flow-production-tracking/archive/refs/heads/main.zip)
   - Unzip the file (it will be named `griptape-nodes-library-flow-production-tracking-main`)
   - Move the folder to your library location and rename it to `griptape-nodes-library-flow-production-tracking` (remove the `-main` suffix)

   **Option B: Using Git** (if you have git installed)

   ```bash
   cd ~/Documents/GriptapeNodes/libraries
   git clone https://github.com/griptape-ai/griptape-nodes-library-flow-production-tracking.git
   ```

1. **Open Griptape Nodes**

1. **Add the library**:

   - Go to **Settings** → **Settings** → **Libraries**
   - Click **Add Library**
   - Add the path to the library folder (ex: `~/Documents/GriptapeNodes/libraries/`)
   - This will automatically discover all libraries located in that folder!

1. **Reload Libraries**

   - Close the settings modal and click **Reload Libraries** in the sidebar

1. Your library will now be available! You can find the nodes in the **Libraries** dropdown on the left sidebar and drag and drop them into your flows.
