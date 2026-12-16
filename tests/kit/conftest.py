"""A fake ShotGrid-ish schema shared by the tests. No tracker is called anywhere in this suite."""

from __future__ import annotations

import os
import tempfile

import pytest

# Never let an engine import write the real user config.
os.environ["GTN_ENGINE_CONFIG_DIR"] = tempfile.mkdtemp(prefix="tracker-kit-gtn-config-")

from flow_tracking._kit.models import Choice, EntityTypeSpec, FieldKind, FieldSpec  # noqa: E402


def _f(code: str, native: str, kind: FieldKind, **kw) -> FieldSpec:
    return FieldSpec(code=code, label=kw.pop("label", code), native_type=native, kind=kind, **kw)


SHOT_FIELDS = [
    _f("code", "text", FieldKind.TEXT, required=True, label="Shot Code"),
    _f("description", "text", FieldKind.TEXT),
    _f(
        "sg_status_list",
        "status_list",
        FieldKind.CHOICE,
        choices=[Choice(value="ip", label="In Progress"), Choice(value="fin", label="Final")],
    ),
    _f("sg_cut_in", "number", FieldKind.NUMBER),
    _f("sg_fps", "float", FieldKind.FLOAT),
    _f("created_at", "date_time", FieldKind.DATETIME, editable=False),
    _f("project", "entity", FieldKind.LINK, link_types=["Project"], required=True),
    _f("sg_sequence", "entity", FieldKind.LINK, link_types=["Sequence"]),
    _f("entity", "entity", FieldKind.LINK, link_types=["Shot", "Asset"]),
    _f("assets", "multi_entity", FieldKind.MULTILINK, link_types=["Asset"]),
    _f("tags", "tag_list", FieldKind.MULTICHOICE),
    _f("open_notes_count", "summary", FieldKind.READONLY, editable=False),
]

SG_OPERATORS = {
    "text": ["is", "is_not", "contains", "not_contains", "starts_with", "ends_with", "in", "not_in"],
    "number": ["is", "is_not", "less_than", "greater_than", "between", "not_between", "in", "not_in"],
    "float": ["is", "is_not", "less_than", "greater_than", "between", "not_between", "in", "not_in"],
    "date_time": [
        "is",
        "is_not",
        "greater_than",
        "less_than",
        "between",
        "in_last",
        "not_in_last",
        "in_next",
        "not_in_next",
        "in_calendar_day",
        "in_calendar_week",
        "in_calendar_month",
    ],
    "entity": ["is", "is_not", "in", "not_in", "type_is", "type_is_not", "name_contains", "name_is"],
    "multi_entity": ["is", "is_not", "in", "not_in", "type_is", "name_contains"],
    "status_list": ["is", "is_not", "in", "not_in"],
    "tag_list": ["is", "is_not", "name_contains"],
    "*": ["is", "is_not", "contains", "in", "not_in", "starts_with"],
}

FT_OPERATORS = {
    "string": ["is", "is_not", "like", "not_like", "in", "not_in"],
    "integer": ["is", "is_not", ">", "<", ">=", "<=", "in", "not_in"],
    "status": ["is", "is_not", "in", "not_in"],
    "*": ["is", "is_not", "like", "in", "not_in", ">", "<"],
}

FT_FIELDS = [
    _f("name", "string", FieldKind.TEXT),
    _f(
        "status.name",
        "status",
        FieldKind.CHOICE,
        choices=[Choice(value=v) for v in ("Not started", "In Progress", "Approved")],
    ),
    _f("custom_attributes.fstart", "integer", FieldKind.NUMBER),
]


@pytest.fixture
def shot() -> EntityTypeSpec:
    return EntityTypeSpec(code="Shot", label="Shot", fields={f.code: f for f in SHOT_FIELDS}, name_field="code")


@pytest.fixture
def shot_fields(shot: EntityTypeSpec) -> dict[str, FieldSpec]:
    return shot.fields
