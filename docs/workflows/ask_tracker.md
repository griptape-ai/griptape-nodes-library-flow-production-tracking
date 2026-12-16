# Ask the tracker

You have a question about the project ("Which comp tasks are on hold?") and don't want to build the filter yourself.
This workflow has an agent write the `sg.find` call, checks it, runs it, and has a second agent answer from the
records. It never writes to Flow Production Tracking.

File: `flow_production_tracking/workflows/flow_ask_tracker.py`, shown in the editor as **Flow - Ask the tracker**. Tags: read-only, agent.

## What it's for

Type a question in **question** and run. The answer shows in **Answer shown**.

You can read exactly what was asked of Flow Production Tracking. The entity type, filters and fields sit on **Find what was asked**,
and its status panel shows the `sg.find` under the outcome.

## How the data flows

```
 Flow Session ──sg──► Shot fields ─┐   (three Finds in schema mode: field_list)
                     ├──► Task fields ─┼─► All the fields ─┐
                     └──► Version fields┘                   ▼
                                  Filter instructions ──► Brief and fields ──► additional_context
                                                                                     │
 question ──────────────────────────────────────────────► prompt ──► Write the filters (Agent)
                                                                                     │ JSON
                                       ┌───────────────┬──────────────┬──────────────┘
                                       ▼               ▼              ▼
                                Get entity_type    Get filters    Get fields   (JsonExtractValue)
                                       └───────────────┼──────────────┘
                                                       ▼
                                             Find what was asked  (checked, then sg.find, limit 200)
                                                       │ entities
                                                       ▼
                         Answer brief ──► Answer context ◄── Records as text (ToText)
                                                │
 question ──────────────────────────► prompt ──► Answer (Agent) ──► Answer shown
```

## What it uses in your Flow Production Tracking

| Entity | Field or status | Where | Why | How to adapt |
|---|---|---|---|---|
| Shot, Task, Version | the whole schema (`schema_field_read`) | Shot / Task / Version fields | Tells the agent which fields exist | Add a schema Find per extra type (below) |
| any of those | whatever the agent picks | Find what was asked | Answers the question | The agent can use dot paths like `entity.Shot.code` |
| Status codes | as listed by the schema | Write the filters | The agent writes codes (`hld`), not labels | Nothing: the schema lists your site's codes |
| Project | `project is <session project>` | Find what was asked, project_only | Keeps the question inside the project | The agent is told not to add it; the node always does |

To let the agent use `Note`, `Asset`, `Playlist` or a custom entity, add a Find in schema mode for it and wire its
field_list into All the fields.

### What keeps the agent honest

- It never reaches Flow Production Tracking. It writes text, and the Find node runs it.
- Wired filters are checked like typed ones: field codes against the loaded schema (the three schema Finds load it),
  operators against each field's type, values in the right shape. A bad filter stops the run with the reason.
- Find is read-only and limited to 200 records.
- The answering agent sees only the records Find returned.

## Before you run it

1. Flow Production Tracking secrets and a Griptape Cloud key (`GT_CLOUD_API_KEY`) in **Settings > API Keys & Secrets**.
2. On **Flow Session**, press **Load entity types** and pick your project.
3. Type your question in **question**.

Both prompts are on the canvas: **Filter instructions** and **Answer brief**. Edit them there.

## What it writes and how to run it safely

Nothing in Flow Production Tracking. It reads three schemas and runs one `sg.find`. The agent calls go to the model on each Agent
node (Griptape Cloud by default) with the question, the field lists and, for the answer, the records found.

## How to test it

```bash
make seed        # demo data with one Comp task on hold in the sandbox project
make workflows   # ask_tracker: checks the field lists, that the agent picked Task, that Find ran, the answer
```

Agent output varies run to run. The test checks the shape (Task, records found, shots named), not exact words.

## Good to know

- If the agent writes a filter on a field that doesn't exist, Find stops with "filter ... isn't a Task field".
  Rephrase the question, or add the type it needs.
- Questions across two types ("versions of shots on hold") work when a dot path covers them, e.g. Version with
  `entity.Shot.sg_status_list`.
- Large schemas make long prompts. Three types is a good balance. Add more only when questions need them.
