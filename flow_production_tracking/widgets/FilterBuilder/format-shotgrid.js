// ShotGrid format: the value is the filter list sg.find takes, rows are the same [field, operator, value] triples.
//   [["sg_status_list", "is", "ip"], ["sg_sequence.Sequence.code", "in", ["SEQ010", "SEQ020"]]]
// A single filter ["code", "is", "SH010"] is accepted too and treated as a list of one.

// Fallback only. The node sends its own table in ui_options.operators; these apply when it doesn't.
export const OPS = {
  text: ["is", "is_not", "contains", "not_contains", "starts_with", "ends_with", "in", "not_in"],
  number: ["is", "is_not", "less_than", "greater_than", "between", "not_between", "in", "not_in"],
  date: ["is", "is_not", "greater_than", "less_than", "between", "in_last", "not_in_last", "in_next", "not_in_next",
    "in_calendar_day", "in_calendar_week", "in_calendar_month"],
  entity: ["is", "is_not", "in", "not_in", "type_is", "type_is_not", "name_contains", "name_not_contains", "name_is"],
  list: ["is", "is_not", "in", "not_in"],
  checkbox: ["is", "is_not"],
  tag_list: ["is", "is_not", "name_contains", "name_not_contains"],
};

export function normalize(value) {
  if (!Array.isArray(value)) return [];
  if (value.length === 3 && typeof value[0] === "string" && typeof value[1] === "string") return [value.slice()];
  return value.filter((f) => Array.isArray(f) && f.length === 3).map((f) => f.slice());
}

export const shotgrid = {
  name: "shotgrid",
  ops: OPS,
  // Rows always work for a list, so this never returns null.
  rows: (value) => normalize(value),
  value: (rows) => rows.map((f) => f.slice()),
  // The raw view edits the rows, so the text is built from them.
  rawFromRows: true,
  text: (rows) => JSON.stringify(normalize(rows)).replace(/\],\[/g, "],\n ["),
  fromText: (text) => {
    const parsed = JSON.parse(text || "[]");
    const next = normalize(parsed);
    if (!Array.isArray(parsed) || (parsed.length && !next.length)) throw new Error("Each filter is [field, operator, value].");
    return next;
  },
  rawLabel: "{ } list",
  count: (value) => normalize(value).length,
};
