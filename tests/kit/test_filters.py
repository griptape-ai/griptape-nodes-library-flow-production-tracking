import pytest
from conftest import FT_FIELDS, FT_OPERATORS, SG_OPERATORS
from flow_tracking._kit.errors import FilterError
from flow_tracking._kit.filters import (
    check_ftrack,
    check_shotgrid,
    normalize_shotgrid,
    operators_for,
    parse_ftrack,
    to_ftrack,
    validate_ftrack,
    validate_shotgrid,
    widget_ui_options,
)
from flow_tracking._kit.models import FieldKind, FieldSpec

# ---- mirrors of widgets/FilterBuilder/test.html -------------------------------------------------------------------


def test_widget_single_filter_accepted():
    assert len(normalize_shotgrid(["code", "is", "SH010"])) == 1


def test_widget_junk_ignored():
    assert len(normalize_shotgrid([["a", "b"], 5, ["x", "is", 1]])) == 1


def test_ft_parse_and():
    assert parse_ftrack('status.name is "In Progress" and parent.name is "SEQ010"') == [
        ["status.name", "is", "In Progress"],
        ["parent.name", "is", "SEQ010"],
    ]


def test_ft_parse_in_and_number():
    assert parse_ftrack('custom_attributes.fstart > 1000 and name in ("SH010", "SH020")') == [
        ["custom_attributes.fstart", ">", 1000],
        ["name", "in", ["SH010", "SH020"]],
    ]


def test_ft_or_stays_text():
    assert parse_ftrack('name is "a" or name is "b"') is None


def test_ft_any_stays_text():
    assert parse_ftrack('assets any (name is "chair")') is None


def test_ft_quotes_inside():
    assert parse_ftrack('name is "a and b"') == [["name", "is", "a and b"]]


def test_ft_round_trip():
    text = 'status.name is "In Progress" and name like "SH0%"'
    assert to_ftrack(parse_ftrack(text)) == text


def test_ft_relation_by_id():
    assert to_ftrack([["parent", "is", {"type": "Sequence", "id": "abc"}]]) == 'parent.id is "abc"'


def test_ft_empty_rows_stay_out_of_the_query():
    assert to_ftrack([["status.name", "is", "In Progress"], ["", "is", None]]) == 'status.name is "In Progress"'


def test_widget_value_shapes_validate(shot_fields):
    # The values the widget stores for each control (test.html) are all valid filters.
    filters = [
        ["sg_cut_in", "between", [1001, 1100]],
        ["sg_status_list", "is", "fin"],
        ["created_at", "in_last", [1, "DAY"]],
        ["entity", "is", {"type": "Shot", "id": 1162}],
        ["entity", "type_is", "Shot"],
        ["sg_status_list", "in", ["ip", "fin"]],
        ["code", "starts_with", "SH0"],
    ]
    assert validate_shotgrid(filters, shot_fields, SG_OPERATORS) == filters


# ---- ShotGrid checks ----------------------------------------------------------------------------------------------


def test_sg_single_triple_is_a_list_of_one(shot_fields):
    assert validate_shotgrid(["code", "is", "SH010"], shot_fields, SG_OPERATORS) == [["code", "is", "SH010"]]


def test_sg_empty_and_json_text(shot_fields):
    assert validate_shotgrid(None, shot_fields, SG_OPERATORS) == []
    assert validate_shotgrid('[["code", "is", "SH010"]]', shot_fields, SG_OPERATORS) == [["code", "is", "SH010"]]
    with pytest.raises(FilterError, match="not text"):
        validate_shotgrid("code is SH010", shot_fields, SG_OPERATORS)


def test_sg_unknown_field_but_dot_path_ok(shot_fields):
    _, problems = check_shotgrid(
        [["nope", "is", 1], ["sg_sequence.Sequence.code", "is", "SEQ010"]], shot_fields, SG_OPERATORS
    )
    assert problems == ["filter 1: nope isn't a field of this type. Use a loaded field code or a dot path."]


def test_sg_operator_must_fit_kind(shot_fields):
    _, problems = check_shotgrid([["sg_cut_in", "contains", "1"]], shot_fields, SG_OPERATORS)
    assert problems and problems[0].startswith("filter 1: contains doesn't fit sg_cut_in (number). Use one of: is,")


def test_sg_dot_path_uses_fallback_operators(shot_fields):
    _, problems = check_shotgrid([["sg_sequence.Sequence.code", "between", [1, 2]]], shot_fields, SG_OPERATORS)
    assert "between doesn't fit sg_sequence.Sequence.code" in problems[0]


@pytest.mark.parametrize(
    ("flt", "needle"),
    [
        (["sg_status_list", "in", "ip"], "takes a list"),
        (["sg_cut_in", "between", [1]], "takes two values"),
        (["created_at", "in_last", [7, "DAYS"]], "[number, unit]"),
        (["created_at", "in_calendar_day", "today"], "whole number"),
        (["entity", "type_is", "Version"], "links to Shot, Asset"),
        (["entity", "is", {"id": 3}], "needs type and id"),
    ],
)
def test_sg_value_shapes(shot_fields, flt, needle):
    _, problems = check_shotgrid([flt], shot_fields, SG_OPERATORS)
    assert len(problems) == 1 and needle in problems[0], problems


def test_sg_junk_is_reported_not_dropped(shot_fields):
    with pytest.raises(FilterError) as err:
        validate_shotgrid([["a", "b"], 5, ["code", "is", "x"]], shot_fields, SG_OPERATORS)
    assert len(err.value.problems) == 2
    assert "filter 1: each filter is [field, operator, value]" in err.value.problems[0]


def test_sg_groups_are_checked_recursively(shot_fields):
    value = [{"filter_operator": "any", "filters": [["code", "is", "a"], ["nope", "is", "b"]]}]
    filters, problems = check_shotgrid(value, shot_fields, SG_OPERATORS)
    assert problems == ["filter 1.2: nope isn't a field of this type. Use a loaded field code or a dot path."]
    _, problems = check_shotgrid([{"filter_operator": "xor", "filters": []}], shot_fields, SG_OPERATORS)
    assert "a group is" in problems[0]


def test_sg_not_loaded_skips_field_codes():
    filters, problems = check_shotgrid([["whatever", "is", 1]], None, SG_OPERATORS)
    assert problems == [] and filters == [["whatever", "is", 1]]


def test_operator_lookup_order():
    f_native = FieldSpec(code="a", native_type="status_list", kind=FieldKind.CHOICE)
    f_kind = FieldSpec(code="b", native_type="weird", kind=FieldKind.CHOICE)
    table = {"status_list": ["is"], "choice": ["in"], "*": ["contains"]}
    assert operators_for(f_native, table) == ["is"]
    assert operators_for(f_kind, table) == ["in"]
    assert operators_for(None, table) == ["contains"]
    assert operators_for(None, {"x": ["a", "b"], "y": ["b", "c"]}) == ["a", "b", "c"]


# ---- ftrack checks ------------------------------------------------------------------------------------------------


def test_ft_valid_clause():
    text = 'status.name is "In Progress" and custom_attributes.fstart > 1000'
    assert validate_ftrack(text, FT_FIELDS, FT_OPERATORS) == text


@pytest.mark.parametrize(
    "text",
    [
        'name is "a" limit 5',
        'select name from Shot where name is "a"',
        'name is "a" order by name',
        'name is "a" ORDER  BY name',
        'name is "a" offset 10',
    ],
)
def test_ft_forbidden_keywords(text):
    with pytest.raises(FilterError, match="isn't allowed in a where clause"):
        validate_ftrack(text, FT_FIELDS, FT_OPERATORS)


def test_ft_keywords_inside_quotes_are_fine():
    assert validate_ftrack('name is "select from limit order by"', FT_FIELDS, FT_OPERATORS)


def test_ft_unbalanced():
    _, problems = check_ftrack('name is "a', FT_FIELDS, FT_OPERATORS)
    assert problems == ["filters: a quote is never closed."]
    _, problems = check_ftrack('name in ("a", "b"', FT_FIELDS, FT_OPERATORS)
    assert problems == ["filters: brackets don't match."]


def test_ft_fields_and_operators_checked():
    _, problems = check_ftrack('nope is "a" and custom_attributes.fstart like "1%"', FT_FIELDS, FT_OPERATORS)
    assert problems[0] == "filter 1: nope isn't a field of this type. Use a loaded field code or a dot path."
    assert problems[1].startswith("filter 2: like doesn't fit custom_attributes.fstart (integer)")


def test_ft_or_expression_only_gets_keyword_checks():
    text = 'nope is "a" or name is "b"'
    assert validate_ftrack(text, FT_FIELDS, FT_OPERATORS) == text


def test_ft_rows_become_text():
    assert validate_ftrack([["name", "is", "SH010"]], FT_FIELDS, FT_OPERATORS) == 'name is "SH010"'


def test_ft_in_needs_a_list():
    _, problems = check_ftrack('name in "SH010"', FT_FIELDS, FT_OPERATORS)
    assert "takes a bracketed list" in problems[0]


# ---- ui_options ---------------------------------------------------------------------------------------------------


def test_widget_ui_options(shot_fields):
    opts = widget_ui_options(shot_fields, SG_OPERATORS, "shotgrid", loaded="Shot · 12 fields · just now", wired=True)
    assert set(opts) == {"fields", "operators", "format", "loaded", "wired"}
    status = next(f for f in opts["fields"] if f["code"] == "sg_status_list")
    assert status == {
        "code": "sg_status_list",
        "label": "sg_status_list",
        "type": "status_list",
        "values": ["ip", "fin"],
    }
    entity = next(f for f in opts["fields"] if f["code"] == "entity")
    assert entity["link_types"] == ["Shot", "Asset"]
    assert opts["operators"]["status_list"] == SG_OPERATORS["status_list"]
    assert opts["operators"]["*"] == SG_OPERATORS["*"]
    assert opts["wired"] is True and opts["format"] == "shotgrid"


def test_widget_ui_options_resolves_operators_by_kind_fallback():
    fields = [FieldSpec(code="x", native_type="enumerator", kind=FieldKind.CHOICE)]
    opts = widget_ui_options(fields, {"choice": ["is", "in"]}, "ftrack", wired=[0, 2])
    assert opts["operators"] == {"enumerator": ["is", "in"]}
    assert opts["wired"] == [0, 2] and opts["loaded"] == ""


def test_sg_empty_in_matches_nothing_and_empty_not_in_excludes_nothing(shot_fields):
    # shotgun_api3 reads values[0] of an in / not_in, so an empty list must never reach it.
    never, always = ["id", "less_than", 1], ["id", "greater_than", 0]
    assert validate_shotgrid([["sg_status_list", "in", []]], shot_fields, SG_OPERATORS) == [never]
    assert validate_shotgrid([["sg_status_list", "not_in", ()]], shot_fields, SG_OPERATORS) == [always]
    nested = [
        {"filter_operator": "any", "filters": [["sg_status_list", "in", []], ["code", "is", "SH010"]]},
        {"filter_operator": "all", "filters": [["sg_status_list", "not_in", []]]},
    ]
    assert validate_shotgrid(nested, shot_fields, SG_OPERATORS) == [
        {"filter_operator": "any", "filters": [never, ["code", "is", "SH010"]]},
        {"filter_operator": "all", "filters": [always]},
    ]
    # Checking the result again (Find does, once match filters are added) passes it through unchanged.
    assert validate_shotgrid([never, always], shot_fields, SG_OPERATORS) == [never, always]
    # Still checked: a bad field or a non-list value is reported, not normalized away.
    with pytest.raises(FilterError):
        validate_shotgrid([["nope", "in", []]], shot_fields, SG_OPERATORS)
