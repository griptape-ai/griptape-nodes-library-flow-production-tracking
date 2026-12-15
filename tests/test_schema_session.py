"""The schema reader, the cache, and Flow Session."""

from __future__ import annotations

import pytest
from flow_tracking import client, schema
from flow_tracking._kit.errors import StaleRunError
from flow_tracking._kit.filters import operators_for
from flow_tracking._kit.models import FieldKind
from flow_tracking._kit.session import REGISTRY
from flow_tracking.session import FlowSession

from tests.fake_shotgun import SCHEMA, FakeShotgun


def test_every_data_type_has_a_kind_and_operators() -> None:
    for data_type in ("text", "number", "float", "checkbox", "date", "date_time", "list", "status_list", "entity"):
        assert data_type in schema.KINDS
        assert schema.OPERATORS[data_type]
    assert schema.kind_of("multi_entity") is FieldKind.MULTILINK
    assert schema.kind_of("summary") is FieldKind.READONLY
    assert schema.kind_of("something_new") is FieldKind.TEXT
    assert "*" in schema.OPERATORS
    assert "in_last" in schema.OPERATORS["date_time"] and "type_is" in schema.OPERATORS["entity"]


def test_field_spec_reads_schema_field_read() -> None:
    spec = schema.entity_type_spec("Shot", SCHEMA["Shot"])
    status = spec.fields["sg_status_list"]
    assert status.kind is FieldKind.CHOICE and status.choice_values() == ["wtg", "ip", "fin"]
    assert status.choices[1].label == "In Progress" and status.default == "wtg"
    assert spec.fields["code"].required and spec.fields["sg_sequence"].link_types == ["Sequence"]
    assert not spec.fields["created_at"].writable and not spec.fields["open_notes_count"].writable
    assert "sg_secret" not in spec.fields  # the project hides it
    assert spec.name_field == "code"
    assert schema.entity_type_spec("Task", SCHEMA["Task"]).name_field == "content"
    assert schema.entity_type_spec("Note", SCHEMA["Note"]).name_field == "subject"
    assert operators_for(status, schema.OPERATORS) == schema.OPERATORS["status_list"]


def test_type_labels_round_trip() -> None:
    assert schema.type_label("CustomEntity01", "Set") == "Set (CustomEntity01)"
    assert schema.type_code("Set (CustomEntity01)") == "CustomEntity01"
    assert schema.type_code("Shot") == "Shot"


def test_fields_are_cached_per_site_project_and_type(fake: FakeShotgun) -> None:
    assert schema.cached_fields("site", 101, "Shot") == (None, "")
    schema.load_fields(fake, "site", {"id": 101}, "Shot")
    spec, loaded = schema.cached_fields("site", 101, "Shot")
    assert spec is not None and "code" in spec.fields and loaded
    assert schema.cached_fields("site", 99, "Shot") == (None, "")
    assert fake.calls[-1] == ("schema_field_read", ("Shot", None), {"project_entity": {"type": "Project", "id": 101}})


def test_session_names_missing_secrets(secrets: dict) -> None:
    secrets.pop("SHOTGRID_API_KEY")
    session = FlowSession(name="s")
    assert "SHOTGRID_API_KEY" in session.status_text()
    with pytest.raises(RuntimeError, match="SHOTGRID_API_KEY"):
        session.execute()


def test_load_entity_types_lists_projects_and_types(fake: FakeShotgun) -> None:
    session = FlowSession(name="s")
    text = session.load_entity_types()
    assert "2 projects" in text
    assert session.choices_of("project") == ["Demo", "Other"]
    session.set_parameter_value("project", "Demo")
    text = session.load_entity_types()
    assert "CustomEntity01 = Set" in text
    types = schema.cached_entity_types("studio.shotgrid.test", 101)
    assert types["CustomEntity01"] == "Set" and "CustomEntity02" not in types
    assert session.metadata["flow_projects"] == {"Demo": 101}


def test_session_run_starts_a_run_and_outputs_a_handle_without_secrets(fake: FakeShotgun, secrets: dict) -> None:
    secrets["SHOTGRID_WRITE_PROJECTS"] = "Demo"
    session = FlowSession(name="s")
    session.set_parameter_value("project", "Demo")
    session.set_parameter_value("run_limit", 7)
    variant, text = session.execute()
    handle = session.parameter_output_values["sg"]
    assert variant == "success" and "Demo (101)" in text and "7 writes" in text
    assert handle["project"] == {"type": "Project", "id": 101, "name": "Demo"}
    assert handle["write_projects"] == ["Demo"]
    assert not any(v in str(handle) for v in (secrets["SHOTGRID_API_KEY"], secrets["SHOTGRID_SCRIPT_NAME"]))
    context = REGISTRY.for_handle(handle)
    assert context.budget.total == 7
    assert session.get_parameter_value("writes_allowed_in").startswith("Demo")
    # A new run makes the old handle stale.
    session.execute()
    with pytest.raises(StaleRunError):
        REGISTRY.for_handle(handle)


def test_session_refuses_an_unknown_project(fake: FakeShotgun) -> None:
    session = FlowSession(name="s")
    session.set_parameter_value("project", "Nope")
    with pytest.raises(RuntimeError, match="No project"):
        session.execute()


def test_connect_keeps_one_shotgun_per_site(fake: FakeShotgun, secrets: dict) -> None:
    from flow_tracking import base

    assert client.connect(base.secret) is client.connect(base.secret)
