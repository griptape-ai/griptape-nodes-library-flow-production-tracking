// FilterBuilder: edit tracker query filters as rows of field, operator, value.
//
// The parameter's value IS the filter, so the same value can come in over a wire. Its shape depends on
// ui_options.format:
//   "shotgrid" (default)  a list of [field, operator, value], as sg.find takes it   (format-shotgrid.js)
//   "ftrack"              the where clause of an ftrack query, as text              (format-ftrack.js)
//
// What the widget reads from ui_options (all optional, set by the node, e.g. after "Load from ShotGrid"):
//   format:     "shotgrid" or "ftrack"
//   fields:     [{code, label, type, values?, link_types?}]   type is the tracker's data type
//   operators:  {data_type: [operator, ...], "*": [...]}       the node's operator table; "*" covers types
//                                                              with no entry and fields with no type; the
//                                                              format's built-in table is only a fallback
//   wired:      [index, ...] filters that came in over a wire (shown read-only), or true for all
//   loaded:     "Shot · 56 fields · 2 min ago"                 shown in the footer
//
// The editor calls update() only when the value changes, so ui_options are re-read on every update() and a
// change to them re-renders even when the value is equal.
//
// Contract: export default (container, props) => ({ cleanup, update }).

import { CALENDAR, KIND, LISTY, RANGE, RELATIVE, UNITS, kindOfType, parseScalar, shapeOf, show } from "./kinds.js";
import { shotgrid } from "./format-shotgrid.js";
import { ftrack } from "./format-ftrack.js";

export { normalize } from "./format-shotgrid.js";
export { parseFtrack, toFtrack } from "./format-ftrack.js";

const FORMATS = { shotgrid, ftrack };

const CSS = `
.gfb{display:flex;flex-direction:column;gap:4px;font:12px/1.3 system-ui,sans-serif;color:var(--foreground,#e6e6e6)}
.gfb-row{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(0,.95fr) minmax(0,1.15fr) 14px;gap:4px;align-items:center}
.gfb-row.wired{opacity:.85}
.gfb input,.gfb select,.gfb textarea{width:100%;box-sizing:border-box;min-width:0;background:var(--background,#1c1d22);
  color:inherit;border:1px solid var(--border,#3a3d46);border-radius:5px;padding:3px 5px;font:inherit}
.gfb select{appearance:none;padding-right:14px;background-image:linear-gradient(45deg,transparent 50%,currentColor 50%),
  linear-gradient(135deg,currentColor 50%,transparent 50%);background-position:calc(100% - 8px) 55%,calc(100% - 5px) 55%;
  background-size:3px 3px;background-repeat:no-repeat}
.gfb input:disabled,.gfb select:disabled,.gfb textarea:disabled{border-style:dashed;color:var(--muted-foreground,#9aa0aa)}
.gfb .bad{border-color:var(--destructive,#ef4444)}
.gfb-pair{display:flex;gap:3px;min-width:0}
.gfb-x{background:none;border:0;color:var(--muted-foreground,#9aa0aa);cursor:pointer;padding:0;font-size:14px;line-height:1}
.gfb-x:hover{color:var(--destructive,#ef4444)}
.gfb-foot{display:flex;gap:10px;align-items:center;color:var(--muted-foreground,#9aa0aa);font-size:11px;padding-top:2px}
.gfb-foot button{background:none;border:0;color:var(--primary,#7aa2ff);cursor:pointer;padding:0;font:inherit}
.gfb-foot .sp{margin-left:auto}
.gfb-banner{font-size:11px;color:var(--muted-foreground,#9aa0aa);border:1px dashed var(--border,#3a3d46);border-radius:5px;padding:3px 6px}
.gfb-msg{font-size:11px;color:var(--destructive,#ef4444)}
.gfb-head{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(0,.95fr) minmax(0,1.15fr) 14px;gap:4px;
  font-size:10px;text-transform:uppercase;letter-spacing:.5px;color:var(--muted-foreground,#9aa0aa)}
.gfb textarea{font:11px/1.4 ui-monospace,Menlo,monospace;min-height:70px;resize:vertical}
`;

function injectCss() {
  if (document.getElementById("gfb-css")) return;
  const s = document.createElement("style");
  s.id = "gfb-css";
  s.textContent = CSS;
  document.head.appendChild(s);
}

// ---- the widget ----------------------------------------------------------------------------

export default function FilterBuilder(container, props) {
  if (container._instance?.wrapper?.isConnected) {
    container._instance.update(props);
    return { cleanup: container._instance.cleanup, update: container._instance.update };
  }
  injectCss();

  const fmtOf = (p) => FORMATS[p.ui_options?.format] || FORMATS.shotgrid;
  const initialRows = fmtOf(props).rows(props.value);
  let state = { filters: initialRows || [], value: props.value, props, raw: initialRows === null, error: "" };
  const wrapper = document.createElement("div");
  wrapper.className = "gfb nodrag nowheel";
  for (const ev of ["pointerdown", "mousedown", "keydown", "wheel"]) wrapper.addEventListener(ev, (e) => e.stopPropagation());
  container.appendChild(wrapper);

  const opts = () => state.props.ui_options || {};
  const fields = () => opts().fields || [];
  const fieldOf = (code) => fields().find((f) => f.code === code);
  const kindOf = (code) => kindOfType(fieldOf(code)?.type);
  // The kind parseScalar gets: "unknown" when the field's data type isn't known, so "Type:id" may be an entity.
  const parseKindOf = (code) => (KIND[fieldOf(code)?.type] ? kindOf(code) : "unknown");
  // A checkbox row shows true until changed, so its value starts as true rather than null.
  const startValue = (code, op) => (RELATIVE.has(op) ? [1, "DAY"] : kindOf(code) === "checkbox" && shapeOf(op) === "v" ? true : null);
  // Operators come from the node (ui_options.operators, keyed by data type). Lookup order: the field's data type,
  // then "*" (also used by unloaded fields and dot paths, which have no type), then the format's built-in table.
  const opsFor = (code) => {
    const f = fieldOf(code);
    const custom = opts().operators || {};
    const usable = (list) => Array.isArray(list) && list.length > 0;
    if (f && usable(custom[f.type])) return custom[f.type];
    if (usable(custom["*"])) return custom["*"];
    const ops = fmtOf(state.props).ops;
    return ops[kindOf(code)] || ops.text;
  };
  const isWired = (i) => {
    const w = opts().wired;
    return w === true || (Array.isArray(w) && w.includes(i));
  };
  const readOnly = (i) => Boolean(state.props.disabled) || isWired(i);

  function emit() {
    state.error = "";
    state.value = fmtOf(state.props).value(state.filters);
    state.props.onChange?.(state.value);
  }

  function el(tag, attrs = {}, kids = []) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "on") for (const [e, fn] of Object.entries(v)) n.addEventListener(e, fn);
      else if (k in n) n[k] = v;
      else n.setAttribute(k, v);
    }
    for (const c of [].concat(kids)) if (c) n.append(c);
    return n;
  }

  function select(values, current, onPick, disabled, labels) {
    const s = el("select", { disabled });
    const empty = current === undefined || current === null || current === "";
    const list = empty ? (values.includes("") ? values : ["", ...values]) : values.includes(current) ? values : [current, ...values];
    if (empty && !labels?.[""]) labels = { ...labels, "": "pick…" };
    for (const v of list) s.append(el("option", { value: v, textContent: labels?.[v] ?? String(v), selected: v === current }));
    s.addEventListener("change", () => { if (s.value !== "" || !empty) onPick(s.value); });
    return s;
  }

  function input(value, onCommit, disabled, placeholder = "value") {
    const i = el("input", { value: value ?? "", disabled, placeholder });
    i.addEventListener("blur", () => onCommit(i.value));
    i.addEventListener("keydown", (e) => { if (e.key === "Enter") i.blur(); });
    return i;
  }

  // The value control changes with the operator and the field's data type.
  function valueControl(f, i, ro) {
    const [code, op, val] = f;
    const kind = parseKindOf(code);
    const field = fieldOf(code);
    const set = (v) => { state.filters[i][2] = v; emit(); };

    // Pairs read the current value at commit time, so editing one half never loses the other.
    const pairNow = (fallback) => (Array.isArray(state.filters[i][2]) ? state.filters[i][2] : fallback).slice();
    const setHalf = (k, v, fallback) => { const p = pairNow(fallback); p[k] = v; set(p); };
    if (RANGE.has(op)) {
      const pair = Array.isArray(val) ? val : [null, null];
      return el("div", { className: "gfb-pair" }, [
        input(show(pair[0]), (t) => setHalf(0, parseScalar(t, kind), [null, null]), ro, "from"),
        input(show(pair[1]), (t) => setHalf(1, parseScalar(t, kind), [null, null]), ro, "to"),
      ]);
    }
    if (RELATIVE.has(op)) {
      const pair = Array.isArray(val) ? val : [1, "DAY"];
      return el("div", { className: "gfb-pair" }, [
        input(show(pair[0]), (t) => setHalf(0, Number(t) || 0, [1, "DAY"]), ro, "n"),
        select(UNITS, pair[1], (u) => setHalf(1, u, [1, "DAY"]), ro),
      ]);
    }
    if (CALENDAR.has(op)) return input(show(val ?? 0), (t) => set(Number(t) || 0), ro, "0 = this one");
    if (op === "type_is" || op === "type_is_not") {
      const types = field?.link_types || [];
      return types.length ? select(types, val, set, ro) : input(show(val), (t) => set(t.trim()), ro, "entity type");
    }
    if (kind === "checkbox") return select(["true", "false"], String(val ?? true), (v) => set(v === "true"), ro);
    if (field?.values?.length && !op.startsWith("name_")) {
      if (LISTY.has(op)) {
        return input(show(val), (t) => set(t.split(",").map((s) => s.trim()).filter(Boolean)), ro, field.values.slice(0, 3).join(", "));
      }
      const labels = Object.fromEntries(field.values.map((v) => [v, v]));
      return select(["", ...field.values], val ?? "", (v) => set(v === "" ? null : v), ro, { "": "(empty)", ...labels });
    }
    if (LISTY.has(op)) {
      return input(show(val), (t) => set(t.split(",").map((s) => parseScalar(s, kind)).filter((x) => x !== null)), ro, "a, b, c");
    }
    const ph = kind === "entity" ? "Type:id, or empty" : kind === "date" ? "YYYY-MM-DD" : "value, or empty";
    return input(show(val), (t) => set(parseScalar(t, kind)), ro, ph);
  }

  function rowFor(f, i) {
    const ro = readOnly(i);
    const [code, op] = f;
    const known = !fields().length || fieldOf(code) || code.includes(".");
    const listId = `gfb-fields-${state.props.nodeName || "n"}-${state.props.parameterName || "p"}`;

    const fieldInput = el("input", { value: code, disabled: ro, placeholder: "field", title: fieldOf(code)?.label || code });
    fieldInput.setAttribute("list", listId);
    if (!known) fieldInput.classList.add("bad");
    fieldInput.addEventListener("change", () => {
      const next = fieldInput.value.trim();
      state.filters[i][0] = next;
      if (!opsFor(next).includes(state.filters[i][1])) state.filters[i][1] = opsFor(next)[0];
      if (kindOf(next) === "checkbox" && typeof state.filters[i][2] !== "boolean") {
        state.filters[i][2] = startValue(next, state.filters[i][1]);
      }
      emit();
      render();
    });

    const ops = opsFor(code);
    const opSelect = select(ops, op, (v) => {
      const before = state.filters[i][1];
      state.filters[i][1] = v;
      if (shapeOf(before) !== shapeOf(v)) state.filters[i][2] = startValue(state.filters[i][0], v);
      emit();
      render();
    }, ro);
    if (!ops.includes(op)) opSelect.classList.add("bad");

    const remove = ro ? el("span") : el("button", { className: "gfb-x", textContent: "×", title: "Remove filter",
      on: { click: () => { state.filters.splice(i, 1); emit(); render(); } } });

    return el("div", { className: `gfb-row${isWired(i) ? " wired" : ""}` }, [fieldInput, opSelect, valueControl(f, i, ro), remove]);
  }

  function renderRaw() {
    const fmt = fmtOf(state.props);
    const current = fmt.rawFromRows ? state.filters : state.value;
    const ta = el("textarea", { value: fmt.text(current),
      disabled: Boolean(state.props.disabled) || opts().wired === true, spellcheck: false });
    ta.addEventListener("blur", () => {
      try {
        const next = fmt.fromText(ta.value);
        if (fmt.rawFromRows) {
          state.filters = next;
          emit();
        } else {
          state.value = next;
          const rows = fmt.rows(next);
          state.filters = rows || [];
          state.props.onChange?.(next);
        }
      } catch (err) {
        state.error = err.message;
      }
      render();
    });
    return ta;
  }

  function render() {
    wrapper.replaceChildren();
    const listId = `gfb-fields-${state.props.nodeName || "n"}-${state.props.parameterName || "p"}`;
    const dl = el("datalist", { id: listId });
    for (const f of fields()) dl.append(el("option", { value: f.code, label: f.label || f.code }));
    wrapper.append(dl);

    const wired = opts().wired;
    const fmt = fmtOf(state.props);
    const rowsOk = fmt.rows(state.value) !== null;
    if (!rowsOk) state.raw = true;
    if (wired === true) wrapper.append(el("div", { className: "gfb-banner", textContent: `${fmt.count(state.value)} filters from a wire` }));
    if (!rowsOk) wrapper.append(el("div", { className: "gfb-banner", textContent: "Uses or, has, any or brackets: edit it as text." }));

    if (state.raw) {
      wrapper.append(renderRaw());
    } else if (state.filters.length) {
      wrapper.append(el("div", { className: "gfb-head" }, [el("span", { textContent: "field" }), el("span", { textContent: "operator" }), el("span", { textContent: "value" }), el("span")]));
      state.filters.forEach((f, i) => wrapper.append(rowFor(f, i)));
    }
    if (state.error) wrapper.append(el("div", { className: "gfb-msg", textContent: state.error }));

    const canAdd = !state.props.disabled && wired !== true && !state.raw;
    wrapper.append(el("div", { className: "gfb-foot" }, [
      canAdd ? el("button", { textContent: "+ filter", on: { click: () => {
        const first = fields()[0]?.code || "";
        state.filters.push([first, opsFor(first)[0], startValue(first, opsFor(first)[0])]);
        emit();
        render();
      } } }) : null,
      rowsOk ? el("button", { textContent: state.raw ? "rows" : fmt.rawLabel, title: "Show the filters as the tracker gets them",
        on: { click: () => { state.raw = !state.raw; state.error = ""; render(); } } }) : null,
      el("span", { className: "sp", textContent: opts().loaded || (fields().length ? `${fields().length} fields` : "fields not loaded") }),
    ]));
  }

  function update(next) {
    const rows = fmtOf(next).rows(next.value);
    const filters = rows || [];
    const same = JSON.stringify(next.value) === JSON.stringify(state.value)
      && JSON.stringify(next.ui_options || {}) === JSON.stringify(state.props.ui_options || {})
      && Boolean(next.disabled) === Boolean(state.props.disabled);
    state.props = next;
    if (same) return; // the server echoing our own change: keep focus where the user is
    state.filters = filters;
    state.value = next.value;
    if (rows === null) state.raw = true;
    render();
  }

  function cleanup() {
    wrapper.remove();
    delete container._instance;
  }

  render();
  container._instance = { wrapper, update, cleanup };
  return { cleanup, update };
}
