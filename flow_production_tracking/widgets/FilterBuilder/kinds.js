// Kinds: the handful of value shapes the widget knows how to edit, and the helpers both formats share.
//
// A field's tracker data type (ShotGrid data_type or ftrack attribute type) maps to a kind. The kind picks the
// value control and, when Python sends no operator table for the data type, the fallback operators.

export const KIND = {
  // ShotGrid data types
  text: "text", color: "text", url: "text", image: "text",
  number: "number", float: "number", duration: "number", percent: "number", timecode: "number",
  date: "date", date_time: "date",
  entity: "entity", multi_entity: "entity",
  list: "list", status_list: "list",
  checkbox: "checkbox", tag_list: "tag_list",
  // ftrack attribute types
  string: "text", integer: "number", boolean: "checkbox", datetime: "date", relation: "entity",
  collection: "entity", enumerator: "list", dynamic_enumerator: "list", status: "list", type: "list",
};

export const UNITS = ["HOUR", "DAY", "WEEK", "MONTH", "YEAR"];
export const LISTY = new Set(["in", "not_in"]);
export const RANGE = new Set(["between", "not_between"]);
export const RELATIVE = new Set(["in_last", "not_in_last", "in_next", "not_in_next"]);
export const CALENDAR = new Set(["in_calendar_day", "in_calendar_week", "in_calendar_month"]);

// A field that is not in the loaded list (a dot path, or nothing loaded yet) edits as text.
export function kindOfType(type) {
  return KIND[type] || "text";
}

// Which value control an operator needs. When it changes, the old value no longer fits.
export function shapeOf(op) {
  if (RANGE.has(op)) return "r";
  if (RELATIVE.has(op)) return "l";
  if (LISTY.has(op)) return "s";
  if (CALENDAR.has(op)) return "c";
  if (op.startsWith("type_is")) return "t";
  if (op.startsWith("name_")) return "n";
  return "v";
}

export function show(v) {
  if (v === null || v === undefined) return "";
  if (typeof v === "object" && !Array.isArray(v) && v.type) return `${v.type}:${v.id}${v.name ? ` ${v.name}` : ""}`;
  if (Array.isArray(v)) return v.map(show).join(", ");
  return String(v);
}

// kind is the field's kind, or "unknown" for a field with no known data type (a dot path, nothing loaded).
// Only entity and unknown fields read "Type:id" as an entity ref, so a text value like "SQ:010" stays text.
export function parseScalar(text, kind) {
  const t = String(text).trim();
  if (t === "") return null;
  const ent = (kind === "entity" || kind === "unknown") && /^([A-Za-z][\w]*):(\d+)$/.exec(t); // Shot:1162 -> entity dict
  if (ent) return { type: ent[1], id: Number(ent[2]) };
  if (kind === "number" && !Number.isNaN(Number(t))) return Number(t);
  if (kind === "checkbox") return t === "true";
  return t;
}
