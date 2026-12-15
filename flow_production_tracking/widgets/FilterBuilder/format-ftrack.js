// ftrack format: the value is the where clause of an ftrack query, as text.
//   'status.name is "In Progress" and parent.name is "SEQ010"'
// Clauses joined by "and" become rows. An expression with or, has, any or brackets has no rows (parseFtrack
// returns null) and stays editable as text only.

// Fallback only. The node sends its own table in ui_options.operators; these apply when it doesn't.
export const FT_OPS = {
  text: ["is", "is_not", "like", "not_like", "in", "not_in"],
  number: ["is", "is_not", ">", "<", ">=", "<=", "in", "not_in"],
  date: [">", "<", ">=", "<=", "is"],
  entity: ["is", "is_not", "in", "not_in"],
  list: ["is", "is_not", "in", "not_in"],
  checkbox: ["is", "is_not"],
  tag_list: ["is", "is_not", "in", "not_in"],
};

const FT_CLAUSE = /^([A-Za-z_][\w.]*)\s+(is_not|is|not_like|like|not_in|in|>=|<=|>|<)\s+(.+)$/;

function splitAnd(text) {
  // Split on " and " outside quotes and brackets. Returns null if the text uses or / has / any / brackets.
  const parts = []; let cur = ""; let q = null; let depth = 0;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) { cur += c; if (c === q && text[i - 1] !== "\\") q = null; continue; }
    if (c === '"' || c === "'") { q = c; cur += c; continue; }
    if (c === "(") depth++;
    if (c === ")") depth--;
    if (depth === 0 && /^\s+and\s+/i.test(text.slice(i)) && /\s/.test(c)) {
      parts.push(cur.trim()); cur = ""; i += text.slice(i).match(/^\s+and\s+/i)[0].length - 1; continue;
    }
    if (depth === 0 && /^\s+or\s+/i.test(text.slice(i))) return null;
    cur += c;
  }
  if (cur.trim()) parts.push(cur.trim());
  return parts;
}

function ftValue(t) {
  t = t.trim();
  if (/^\(.*\)$/.test(t)) {
    const inner = t.slice(1, -1).trim();
    return inner ? inner.split(/\s*,\s*/).map(ftValue) : [];
  }
  if (/^".*"$|^'.*'$/.test(t)) return t.slice(1, -1).replace(/\\(["'])/g, "$1");
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
  if (/^(true|false)$/i.test(t)) return /^true$/i.test(t);
  return undefined; // not a plain value: has(...), any(...), a nested expression
}

export function parseFtrack(text) {
  const src = String(text ?? "").trim();
  if (!src) return [];
  const parts = splitAnd(src);
  if (!parts) return null;
  const rows = [];
  for (const part of parts) {
    const m = FT_CLAUSE.exec(part);
    if (!m) return null;
    const v = ftValue(m[3]);
    if (v === undefined) return null;
    rows.push([m[1], m[2], v]);
  }
  return rows;
}

function ftLiteral(v) {
  if (Array.isArray(v)) return `(${v.map(ftLiteral).join(", ")})`;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (v && typeof v === "object" && v.id) return `"${v.id}"`;
  return `"${String(v ?? "").replace(/"/g, '\\"')}"`;
}

export function toFtrack(rows) {
  return rows.filter((r) => r[0] && r[2] !== null && r[2] !== undefined).map(([f, op, v]) => {
    // A relation compared by id: parent is "<id>" is written parent.id is "<id>".
    const field = v && typeof v === "object" && !Array.isArray(v) && v.id && !f.endsWith(".id") ? `${f}.id` : f;
    return `${field} ${op} ${ftLiteral(v)}`;
  }).join(" and ");
}

export const ftrack = {
  name: "ftrack",
  ops: FT_OPS,
  // null when the expression can't be shown as rows.
  rows: (value) => parseFtrack(value),
  value: (rows) => toFtrack(rows),
  // The raw view edits the expression text itself, which may have no rows.
  rawFromRows: false,
  text: (value) => String(value ?? ""),
  fromText: (text) => text.trim(),
  rawLabel: "expression",
  count: (value) => (parseFtrack(value) || [value]).length,
};
