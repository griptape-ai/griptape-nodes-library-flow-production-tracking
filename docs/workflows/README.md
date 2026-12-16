# Flow Production Tracking workflows

Seven ready-made workflows ship with this library. Open one from the editor's templates, pick your project on
**Flow Session**, set its inputs and run.

In the editor they're called **Flow - My day**, **Flow - Morning status** and so on. The files are
`flow_production_tracking/workflows/flow_<name>.py`. The prefix keeps them apart from other libraries' workflows of the same names.

Read-only workflows can run any time. Workflows that write ship with every write node on **dry run**: run once, read
what each node would do, then switch those nodes to **execute** and run again.

| Workflow | Who | What you get | Writes |
|---|---|---|---|
| [my_day](my_day.md) | Artists | Your open tasks, latest version with thumbnail, open notes, as a page | No |
| [morning_status](morning_status.md) | Producers | Tasks by state per sequence, holds, what changed, an agent's summary | No |
| [publish_render](publish_render.md) | TDs, artists | A movie becomes a Version on its shot and task, task set to Pending Review | Yes |
| [dailies_playlist](dailies_playlist.md) | Producers, coordinators | Versions waiting for review in a new Playlist, in submission order | Yes |
| [shot_setup](shot_setup.md) | TDs | A sequence, its shots and one task per step on each | Yes |
| [ask_tracker](ask_tracker.md) | Anyone | A plain-words question answered from Flow Production Tracking | No |
| [client_delivery_intake](client_delivery_intake.md) | Editorial, coordinators | Shots from a client's cut list, each with its edit-reference clip | Yes |

## Every page has the same parts

Each workflow doc starts with what it's for and a diagram of the nodes and wires. A table lists the entities, fields
and statuses it uses, where, why, and how to adapt each to your site. Then come the inputs to set, what it writes and
how to run it safely, and how to test it.

On the canvas, every stage has a Note saying what it does and what to change.

## Your site is different. Now what?

Most sites rename statuses, add custom fields or use episodes. The tables in each doc say where each field is used.
The usual changes:

- **Statuses**: edit the Find filters that name codes, and `state_map` on the Report nodes.
- **Custom fields**: add them under a Find's `fields` or a Create's `fields`, then to a Report's `columns`.
- **Episodes or custom entities**: dot paths reach through links, e.g. `entity.Shot.sg_sequence.Sequence.episode`.

## Test them

```bash
make seed        # demo data in the sandbox project: GTN010-GTN040, 14 shots, 42 tasks, 36 versions, 6 notes
make workflows   # all seven, headless, against the real site: dry run, execute, checks, cleanup
make unseed      # retire the demo data
```

`make workflows` writes only in the sandbox project and retires everything the tests make. The seed data stays.

All three read the sandbox project from the environment: `FLOW_TEST_PROJECT` (its name) and `FLOW_TEST_PROJECT_ID`
(its id). `make seed` also takes `FLOW_TEST_ASSIGNEE_ID`, a HumanUser to assign some demo tasks to, and `make
workflows` takes `FLOW_TEST_ARTIST`, that person's name, for My day.

## Rebuild them

The workflow files are built by `scripts/build_workflows.py` through engine requests, then saved by the engine:

```bash
make build-workflows
```

Edit the builder, not the saved files. The build runs without Flow Production Tracking secrets, so the files hold no site names or
schema, and Session's project is left for you to pick.
