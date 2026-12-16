# FilterBuilder widget

A Griptape Nodes parameter widget for building tracker query filters. One row per filter: field, operator, value.
It speaks two formats: ShotGrid filter lists and ftrack where clauses.

The parameter's value is the filter itself, so what you build by hand and what you wire in have the same shape.

## Files

| File | What's in it |
|---|---|
| `FilterBuilder.js` | The entry point and default export. DOM, state, `update()` and `cleanup()`. |
| `format-shotgrid.js` | ShotGrid list format: rows to and from `[[field, op, value], ...]`, the raw JSON text view, fallback operators. |
| `format-ftrack.js` | ftrack where-clause format: parse and serialize, rows for clauses joined by `and`, fallback operators. |
| `kinds.js` | Maps tracker data types to kinds (text, number, date, entity, list, checkbox, tag_list) and the value helpers both formats share. |
| `test.html` | Browser checks. Imports `FilterBuilder.js` as an ES module. |
| `run_tests.sh` | Serves this folder on `127.0.0.1`, runs `test.html` in headless Chrome, prints PASS/FAIL. |

The siblings are plain ES module imports (`import { shotgrid } from "./format-shotgrid.js"`), so keep the folder
together.

## Ship it in a library

Manifest widget paths must be inside the library, so a library can't point at the kit. Copy the whole
`widgets/FilterBuilder/` folder into the library's own `widgets/` folder and register it in
`griptape_nodes_library.json`:

```json
"widgets": [{ "name": "FilterBuilder", "path": "widgets/FilterBuilder/FilterBuilder.js" }]
```

## Value format

Picked by `ui_options.format`.

### ShotGrid (`"shotgrid"`, the default)

A list of `[field, operator, value]`, as `sg.find` takes it:

```python
[["sg_sequence.Sequence.code", "is", "SEQ010"],
 ["sg_status_list", "in", ["ip", "rev"]],
 ["created_at", "in_last", [7, "DAY"]]]
```

A single filter, `["code", "is", "SH010"]`, is accepted too. The widget treats it as a list of one.

The value control changes with the operator. Each one stores what `sg.find` expects:

| Operator | Control | Stored value |
|---|---|---|
| `is`, `contains`... | text box, or a dropdown for list and status fields | `"ip"`, `1001`, or `null` for empty |
| `in`, `not_in` | comma-separated text | `["ip", "rev"]` |
| `between` | two boxes | `[1001, 1100]` |
| `in_last`, `in_next` | number and unit | `[7, "DAY"]` |
| `in_calendar_day`... | number | `0` for this one, `-1` for the last one |
| `type_is` | dropdown of the field's link types | `"Shot"` |
| entity `is` | `Type:id` text | `{"type": "Shot", "id": 1162}` |

Numbers are stored as numbers when the field is a number type. **{ } list** switches to the raw list as JSON text,
for pasting filters from a script.

### ftrack (`"ftrack"`)

The where clause of an ftrack query, as a string:

```python
'status.name is "In Progress" and parent.name is "SEQ010"'
```

Clauses joined by `and` show as rows. An expression that uses `or`, `has`, `any` or brackets can't be shown as rows,
so the widget opens it as text and says why. **expression** switches any value to the text view. A relation
compared by id is written `parent.id is "<id>"`. Rows with an empty value are left out of the expression.

## What the widget reads from `ui_options`

All keys are optional.

| Key | What it does |
|---|---|
| `format` | `"shotgrid"` (default) or `"ftrack"`. |
| `fields` | `[{code, label, type, values, link_types}]`. `type` is the tracker's data type (ShotGrid `data_type`, ftrack attribute type). `values` fills the dropdown for list and status fields, `link_types` the `type_is` dropdown for entity fields. |
| `operators` | `{data_type: [operator, ...], "*": [operator, ...]}`. The node's operator table, and the one the widget uses. For each row the widget takes `operators[field.type]`, else `operators["*"]`, else the format's built-in table for the field's kind. An empty list counts as missing. Fields that aren't loaded and dot paths have no type, so they get `"*"` when it's there. |
| `wired` | `true` when the whole value comes from a wire (rows read-only, no **+ filter**), or a list of row indexes. |
| `loaded` | Footer text, e.g. `"Shot · 56 fields · 2 min ago"`. |

Data types map to kinds in `kinds.js`. A field that isn't in `fields` edits as text and gets `operators["*"]`, or the
fallback text operators without it. The field box takes any text, so dot paths like `sg_sequence.Sequence.code` work. A field code that isn't
loaded and isn't a dot path is outlined red, and so is an operator that doesn't fit the field.

## Node side: pushing new `ui_options`

The editor calls the widget's `update()` only when the parameter's value changes, not when only `ui_options` change
(the editor's widget contract). So after a load, set `ui_options` and then resend the current value. The resend
carries the new `ui_options` with it, and `update()` re-renders when they differ, even though the value is equal.

```python
param = self.get_parameter_by_name("filters")
param.update_ui_options({"fields": fields, "operators": operators, "loaded": f"{entity_type} · {len(fields)} fields"})
current = self.get_parameter_value("filters")
# ShotGrid: a new list object, so the editor sees a change.
self.set_parameter_value("filters", list(current))
# ftrack: resend the same string.
# self.set_parameter_value("filters", current)
```

`set_parameter_value` runs the node's `before_value_set` / `after_value_set`, so those must not start another load.

Keep `fields` small: send only `code`, `label`, `type`, `values` and `link_types`. `ui_options` are saved in the
workflow file, so a full schema makes every saved workflow bigger. The upside is that a reopened workflow shows the
saved fields straight away.

To clear a key, set it to `None` or `[]`. The editor shallow-merges `ui_options`, so a key you drop on the engine
side stays in the editor.

When a wire connects to the parameter, set `"wired": True`; set it back to `False` when the wire is removed.

An `update()` with the same value, the same `ui_options` and the same `disabled` state does nothing, so the server
echoing the user's own edit never steals focus.

## Test it

```bash
sh widgets/FilterBuilder/run_tests.sh
```

It needs `python3`, `curl` and Google Chrome (set `CHROME=/path/to/chrome` for another binary). It prints one line
per check and exits non-zero on any FAIL or if the number of checks isn't the expected 39. The checks cover: adding
rows, field and operator changes, each ShotGrid value shape, wired rows, the raw list, cleanup, ftrack parsing and
serializing, ftrack rows and text view, operators taken from `ui_options` for both formats, the `"*"` operators for dot paths in both formats, a `ui_options`-only
change re-rendering, and an identical update not re-rendering.

When you add or remove a check in `test.html`, update `EXPECTED` in `run_tests.sh`.

## Good to know

- Not tested in the real editor yet. The contract follows `WidgetLoader.tsx` in griptape-vsl-gui.
- Nested ShotGrid `{"filter_operator": "any", "filters": [...]}` groups aren't supported. Find's `filter_operator`
  covers all or any across the whole list.
