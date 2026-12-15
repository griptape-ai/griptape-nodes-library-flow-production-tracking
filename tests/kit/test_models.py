from datetime import UTC, datetime

from flow_tracking._kit.models import FieldKind, ParamSpec, Ref, SchemaSnapshot


def test_required_and_writable_codes(shot):
    assert shot.required_codes() == ["code", "project"]
    assert "created_at" not in shot.writable_codes()
    assert "open_notes_count" not in shot.writable_codes()
    assert shot.fields["sg_status_list"].choice_values() == ["ip", "fin"]


def test_snapshot_round_trips_through_json(shot):
    snap = SchemaSnapshot(
        site="https://x.shotgrid.autodesk.com",
        project=Ref(type="Project", id=101, name="Demo"),
        types={"Shot": shot},
        loaded_at=datetime(2026, 12, 4, tzinfo=UTC),
    )
    again = SchemaSnapshot.model_validate_json(snap.model_dump_json())
    assert again == snap
    assert again.types["Shot"].fields["assets"].kind is FieldKind.MULTILINK


def test_ref_as_dict_skips_empty_name():
    assert Ref(type="Shot", id=1).as_dict() == {"type": "Shot", "id": 1}
    assert Ref(type="Shot", id="abc", name="SH010").as_dict() == {"type": "Shot", "id": "abc", "name": "SH010"}


def test_param_signature_ignores_cosmetics():
    a = ParamSpec(name="x", kind=FieldKind.CHOICE, choices=("a",), tooltip="t")
    b = ParamSpec(name="x", kind=FieldKind.CHOICE, choices=("a", "b"), label="X", required=True)
    c = ParamSpec(name="x", kind=FieldKind.TEXT)
    assert a.signature() == b.signature()
    assert a.signature() != c.signature()
    assert ParamSpec(name="x", kind=FieldKind.TEXT, output=True).signature() != c.signature()
