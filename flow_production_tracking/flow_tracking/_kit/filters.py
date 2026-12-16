"""Server-side filter checks and the FilterBuilder widget's `ui_options`.

Filters can arrive over a wire from any node, an agent included, so Python checks them before a Find sends them.

- ShotGrid: the list `sg.find` takes, `[[field, operator, value], ...]`. A single `[field, operator, value]` is a
  list of one. `{"filter_operator": "all"|"any", "filters": [...]}` groups are checked recursively.
  An empty `in` list matches nothing and an empty `not_in` list excludes nothing (sent as an always-false /
  always-true id test, since shotgun_api3 can't send an empty list).
- ftrack: the where clause of a query, as text. Clauses joined by "and" are checked field by field. An expression
  using or / has / any / brackets is checked for keywords and balance only. `select`, `from`, `limit`, `offset`
  and `order by` outside quotes are refused: the node builds those parts of the query itself.

Fields must be loaded codes or dot paths (`sg_sequence.Sequence.code`). Operators come from an operator table the
LIBRARY supplies (Python is the single source; the widget gets the same table through `ui_options`):

    OperatorTable = {key: [operator, ...]}

`key` is a field's `native_type` ("status_list"), or a `FieldKind` value ("choice") as a fallback, or "*" for
fields nobody listed (dot paths, fields not loaded). Lookup order: native_type, kind, "*". If "*" is missing,
an unlisted field accepts any operator found anywhere in the table.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from .errors import FilterError
from .models import FieldKind, FieldSpec

OperatorTable = Mapping[str, Sequence[str]]
Format = Literal["shotgrid", "ftrack"]

FALLBACK = "*"

SG_UNITS = ("HOUR", "DAY", "WEEK", "MONTH", "YEAR")
SG_LISTY = frozenset({"in", "not_in"})
SG_RANGE = frozenset({"between", "not_between"})
SG_RELATIVE = frozenset({"in_last", "not_in_last", "in_next", "not_in_next"})
SG_CALENDAR = frozenset({"in_calendar_day", "in_calendar_week", "in_calendar_month"})
SG_TYPE = frozenset({"type_is", "type_is_not"})
SG_GROUP_OPERATORS = ("all", "any")
# What an empty in / not_in list becomes. shotgun_api3 reads values[0] of an in / not_in on any field but id, so an
# empty list raises IndexError there. Record ids start at 1, so these are always false / always true, which keeps
# the meaning inside any/all groups: `in []` matches nothing, `not_in []` excludes nothing.
SG_MATCH_NOTHING: list[Any] = ["id", "less_than", 1]
SG_MATCH_EVERYTHING: list[Any] = ["id", "greater_than", 0]

FT_LISTY = frozenset({"in", "not_in"})
FT_FORBIDDEN = ("select", "from", "limit", "offset", "order by")


# ---- shared ------------------------------------------------------------------------------------------------------


def _field_map(fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None) -> dict[str, FieldSpec] | None:
    if fields is None:
        return None
    if isinstance(fields, Mapping):
        return dict(fields)
    return {f.code: f for f in fields}


def operators_for(field: FieldSpec | None, operators: OperatorTable) -> list[str]:
    """The operators a field offers. `field` None: a dot path or a field that isn't loaded."""
    if field is not None:
        for key in (field.native_type, field.kind.value if isinstance(field.kind, FieldKind) else str(field.kind)):
            if key and key in operators:
                return list(operators[key])
    if FALLBACK in operators:
        return list(operators[FALLBACK])
    seen: dict[str, None] = {}
    for ops in operators.values():
        seen.update(dict.fromkeys(ops))
    return list(seen)


def _check_field_and_operator(
    code: Any,
    op: Any,
    fields: dict[str, FieldSpec] | None,
    operators: OperatorTable,
    where: str,
) -> tuple[list[str], FieldSpec | None]:
    problems: list[str] = []
    if not isinstance(code, str) or not code.strip():
        return [f"{where}: the field must be a field code, got {code!r}."], None
    if not isinstance(op, str) or not op.strip():
        return [f"{where}: the operator must be text, got {op!r}."], None
    field = fields.get(code) if fields is not None else None
    if fields is not None and field is None and "." not in code:
        problems.append(f"{where}: {code} isn't a field of this type. Use a loaded field code or a dot path.")
        return problems, None
    allowed = operators_for(field, operators)
    if op not in allowed:
        kind = f" ({field.native_type or field.kind})" if field is not None else ""
        problems.append(f"{where}: {op} doesn't fit {code}{kind}. Use one of: {', '.join(allowed)}.")
    return problems, field


# ---- ShotGrid -----------------------------------------------------------------------------------------------------


def _is_triple(value: Any) -> bool:
    return (
        isinstance(value, list | tuple) and len(value) == 3 and isinstance(value[0], str) and isinstance(value[1], str)
    )


def normalize_shotgrid(value: Any) -> list[list[Any]]:
    """What the widget shows: a list of [field, operator, value]; a single triple is a list of one; junk dropped.

    Mirrors `normalize()` in FilterBuilder.js. For checking wired input use `check_shotgrid`, which reports junk.
    """
    if not isinstance(value, list | tuple):
        return []
    if _is_triple(value):
        return [list(value)]
    return [list(f) for f in value if isinstance(f, list | tuple) and len(f) == 3]


def _sg_value_problem(op: str, value: Any, field: FieldSpec | None) -> str | None:
    if op in SG_LISTY:
        if not isinstance(value, list | tuple):
            return f"{op} takes a list of values, e.g. ['ip', 'rev']."
    elif op in SG_RANGE:
        if not (isinstance(value, list | tuple) and len(value) == 2):
            return f"{op} takes two values, e.g. [1001, 1100]."
    elif op in SG_RELATIVE:
        if not (
            isinstance(value, list | tuple)
            and len(value) == 2
            and isinstance(value[0], int)
            and not isinstance(value[0], bool)
            and value[1] in SG_UNITS
        ):
            return f"{op} takes [number, unit] with unit one of {', '.join(SG_UNITS)}, e.g. [7, 'DAY']."
    elif op in SG_CALENDAR:
        if not isinstance(value, int) or isinstance(value, bool):
            return f"{op} takes a whole number: 0 for this one, -1 for the last one."
    elif op in SG_TYPE:
        if not isinstance(value, str):
            return f"{op} takes an entity type name, e.g. 'Shot'."
        if field is not None and field.link_types and value not in field.link_types:
            return f"{op} {value}: {field.code} links to {', '.join(field.link_types)}."
    elif isinstance(value, dict) and not ("type" in value and "id" in value):
        return "an entity value needs type and id, e.g. {'type': 'Shot', 'id': 1162}."
    return None


def check_shotgrid(
    value: Any,
    fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None,
    operators: OperatorTable,
) -> tuple[list[Any], list[str]]:
    """(the filter list to send, problems). `fields` None: the type isn't loaded, so field codes aren't checked."""
    field_map = _field_map(fields)
    problems: list[str] = []
    if value is None or value == "":
        return [], problems
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [], ["filters must be a list of [field, operator, value], not text."]
    if isinstance(value, Mapping):
        value = [value]
    if not isinstance(value, list | tuple):
        return [], [f"filters must be a list of [field, operator, value], got {type(value).__name__}."]
    if _is_triple(value):
        value = [value]
    out = _check_sg_list(list(value), field_map, operators, problems, prefix="filter ")
    return out, problems


def _check_sg_list(
    items: list[Any],
    fields: dict[str, FieldSpec] | None,
    operators: OperatorTable,
    problems: list[str],
    prefix: str,
) -> list[Any]:
    out: list[Any] = []
    for i, item in enumerate(items, start=1):
        where = f"{prefix}{i}"
        if isinstance(item, Mapping):
            group_op = item.get("filter_operator")
            inner = item.get("filters")
            if group_op not in SG_GROUP_OPERATORS or not isinstance(inner, list | tuple):
                problems.append(
                    f"{where}: a group is {{'filter_operator': 'all' or 'any', 'filters': [...]}}, got {dict(item)!r}."
                )
                continue
            out.append(
                {
                    "filter_operator": group_op,
                    "filters": _check_sg_list(list(inner), fields, operators, problems, prefix=f"{where}."),
                }
            )
            continue
        if not isinstance(item, list | tuple) or len(item) != 3:
            problems.append(f"{where}: each filter is [field, operator, value], got {item!r}.")
            continue
        code, op, val = item
        if list(item) in (SG_MATCH_NOTHING, SG_MATCH_EVERYTHING):
            out.append(list(item))
            continue
        found, field = _check_field_and_operator(code, op, fields, operators, where)
        if not found and op in SG_LISTY and isinstance(val, list | tuple) and not val:
            out.append(list(SG_MATCH_NOTHING if op == "in" else SG_MATCH_EVERYTHING))
            continue
        problems.extend(found)
        if not found:
            value_problem = _sg_value_problem(op, val, field)
            if value_problem:
                problems.append(f"{where} ({code} {op}): {value_problem}")
        out.append([code, op, list(val) if isinstance(val, tuple) else val])
    return out


def validate_shotgrid(
    value: Any,
    fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None,
    operators: OperatorTable,
) -> list[Any]:
    filters, problems = check_shotgrid(value, fields, operators)
    if problems:
        raise FilterError(problems)
    return filters


# ---- ftrack -------------------------------------------------------------------------------------------------------

_FT_CLAUSE = re.compile(r"^([A-Za-z_][\w.]*)\s+(is_not|is|not_like|like|not_in|in|>=|<=|>|<)\s+(.+)$", re.S)
_FT_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def _blank_quotes(text: str) -> tuple[str, str | None]:
    """The text with quoted parts blanked out (same length), and an error if a quote is never closed."""
    out = []
    quote: str | None = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and i + 1 < len(text):
                out.append("  ")
                i += 2
                continue
            if c == quote:
                quote = None
                out.append(c)
            else:
                out.append(" ")
        else:
            if c in "\"'":
                quote = c
            out.append(c)
        i += 1
    return "".join(out), ("a quote is never closed" if quote else None)


def _split_and(text: str) -> list[str] | None:
    """Split on "and" outside quotes and brackets. None when the text uses or / brackets at the top level."""
    blank, _ = _blank_quotes(text)
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    while i < len(text):
        c = blank[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and c.isspace():
            rest = blank[i:]
            m_and = re.match(r"\s+and\s+", rest, re.I)
            if m_and:
                parts.append(text[start:i].strip())
                i += m_and.end()
                start = i
                continue
            if re.match(r"\s+or\s+", rest, re.I):
                return None
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _ft_value(text: str) -> Any:
    """A plain literal: "text", 'text', a number, true / false, or a bracketed list of those. Else `...`."""
    t = text.strip()
    if t.startswith("(") and t.endswith(")"):
        inner = t[1:-1].strip()
        if not inner:
            return []
        items = [_ft_value(part) for part in _split_commas(inner)]
        return ... if any(item is ... for item in items) else items
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        body = t[1:-1]
        if re.search(rf"(?<!\\){t[0]}", body):
            return ...
        return re.sub(r"\\([\"'])", r"\1", body)
    if _FT_NUMBER.match(t):
        return float(t) if "." in t else int(t)
    if t.lower() in ("true", "false"):
        return t.lower() == "true"
    return ...


def _split_commas(text: str) -> list[str]:
    blank, _ = _blank_quotes(text)
    parts, start = [], 0
    for i, c in enumerate(blank):
        if c == ",":
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def parse_ftrack(text: Any) -> list[list[Any]] | None:
    """Rows from a where clause joined by "and", or None when it needs the text view. Mirrors `parseFtrack()`."""
    src = str(text or "").strip()
    if not src:
        return []
    parts = _split_and(src)
    if parts is None:
        return None
    rows = []
    for part in parts:
        m = _FT_CLAUSE.match(part)
        if not m:
            return None
        value = _ft_value(m.group(3))
        if value is ...:
            return None
        rows.append([m.group(1), m.group(2), value])
    return rows


def _ft_literal(value: Any) -> str:
    if isinstance(value, list | tuple):
        return "(" + ", ".join(_ft_literal(v) for v in value) + ")"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, Mapping) and value.get("id"):
        return f'"{value["id"]}"'
    escaped = str("" if value is None else value).replace('"', '\\"')
    return f'"{escaped}"'


def to_ftrack(rows: Iterable[Sequence[Any]]) -> str:
    """Rows back to a where clause. A relation compared by id becomes `<field>.id`. Mirrors `toFtrack()`."""
    out = []
    for code, op, value in rows:
        if not code or value is None:
            continue
        field = code
        if isinstance(value, Mapping) and value.get("id") and not code.endswith(".id"):
            field = f"{code}.id"
        out.append(f"{field} {op} {_ft_literal(value)}")
    return " and ".join(out)


def check_ftrack(
    value: Any,
    fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None,
    operators: OperatorTable,
) -> tuple[str, list[str]]:
    """(the where clause to send, problems). Rows (a list of [field, op, value]) are turned into text first."""
    field_map = _field_map(fields)
    if value is None:
        return "", []
    if isinstance(value, list | tuple):
        rows = [list(r) for r in value]
        bad = [r for r in rows if len(r) != 3]
        if bad:
            return "", [f"each filter is [field, operator, value], got {bad[0]!r}."]
        value = to_ftrack(rows)
    if not isinstance(value, str):
        return "", [f"filters must be a where clause (text), got {type(value).__name__}."]
    text = value.strip()
    if not text:
        return "", []
    problems: list[str] = []
    blank, quote_problem = _blank_quotes(text)
    if quote_problem:
        problems.append(f"filters: {quote_problem}.")
    depth = 0
    for c in blank:
        depth += (c == "(") - (c == ")")
        if depth < 0:
            break
    if depth != 0:
        problems.append("filters: brackets don't match.")
    for word in FT_FORBIDDEN:
        pattern = r"\b" + r"\s+".join(word.split()) + r"\b"
        if re.search(pattern, blank, re.I):
            problems.append(
                f"filters: {word} isn't allowed in a where clause. The node builds the rest of the query; "
                f"use its own settings for fields, limit and order."
            )
    if problems:
        return text, problems
    rows = parse_ftrack(text)
    if rows is None:
        return text, problems  # or / has / any / brackets: sent as text, fields not checked
    for i, (code, op, val) in enumerate(rows, start=1):
        where = f"filter {i}"
        found, _field = _check_field_and_operator(code, op, field_map, operators, where)
        problems.extend(found)
        if not found and op in FT_LISTY and not isinstance(val, list):
            problems.append(f'{where} ({code} {op}): {op} takes a bracketed list, e.g. ("a", "b").')
    return text, problems


def validate_ftrack(
    value: Any,
    fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None,
    operators: OperatorTable,
) -> str:
    text, problems = check_ftrack(value, fields, operators)
    if problems:
        raise FilterError(problems)
    return text


# ---- the widget ---------------------------------------------------------------------------------------------------


def widget_field(field: FieldSpec) -> dict[str, Any]:
    """One entry of `ui_options.fields`."""
    entry: dict[str, Any] = {"code": field.code, "label": field.label or field.code, "type": field.native_type}
    if field.choices:
        entry["values"] = field.choice_values()
    if field.link_types:
        entry["link_types"] = list(field.link_types)
    return entry


def widget_ui_options(
    fields: Mapping[str, FieldSpec] | Iterable[FieldSpec] | None,
    operators: OperatorTable,
    format: Format = "shotgrid",  # noqa: A002 - the widget's own key name
    loaded: str | None = None,
    wired: bool | Sequence[int] = False,
) -> dict[str, Any]:
    """The FilterBuilder keys to merge into the `filters` parameter's `ui_options`.

    `operators` is resolved per native type of the given fields, so the widget looks each field's type up
    directly; the "*" entry (if any) is passed for dot paths and fields that aren't loaded.
    """
    field_map = _field_map(fields) or {}
    resolved: dict[str, list[str]] = {}
    for field in field_map.values():
        if field.native_type and field.native_type not in resolved:
            resolved[field.native_type] = operators_for(field, operators)
    if FALLBACK in operators:
        resolved[FALLBACK] = list(operators[FALLBACK])
    return {
        "fields": [widget_field(f) for f in field_map.values()],
        "operators": resolved,
        "format": format,
        "loaded": loaded or "",
        "wired": wired if isinstance(wired, bool) else list(wired),
    }
