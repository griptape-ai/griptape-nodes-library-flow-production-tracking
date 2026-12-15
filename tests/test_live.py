"""Live tests against the real Flow Production Tracking site (`make test-live`).

Writes ONLY in the sandbox project named by FLOW_TEST_PROJECT (with its id in FLOW_TEST_PROJECT_ID):
SHOTGRID_WRITE_PROJECTS is set to it for the run, so the nodes themselves refuse anything else. Without those two
variables the tests skip. Every record made is named "gtn-test-...", kept under 20 per run, and retired
(sg.delete) in a finally block, which prints the ids it retired. Credentials come from
~/.config/griptape_nodes/.env and are never printed.
"""

from __future__ import annotations

import os
import secrets as pysecrets
from pathlib import Path
from typing import Any

import pytest
from flow_tracking import base, client, schema

pytestmark = pytest.mark.live

ENV = Path.home() / ".config/griptape_nodes/.env"
PROJECT_NAME = os.environ.get("FLOW_TEST_PROJECT", "").strip()
PROJECT_ID = int(os.environ.get("FLOW_TEST_PROJECT_ID", "0") or 0)


def _load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in ENV.read_text().splitlines() if ENV.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@pytest.fixture(scope="module")
def live_env() -> dict[str, str]:
    values = {k: v for k, v in _load_env().items() if k.startswith("SHOTGRID_")}
    values.update({k: v for k, v in os.environ.items() if k in client.REQUIRED_SECRETS})
    missing = client.missing_secrets(lambda k: values.get(k, ""))
    if missing:
        pytest.skip(f"no Flow Production Tracking credentials ({', '.join(missing)}) in {ENV}")
    if not PROJECT_NAME or not PROJECT_ID:
        pytest.skip("set FLOW_TEST_PROJECT and FLOW_TEST_PROJECT_ID to a sandbox project the tests may write in")
    values["SHOTGRID_WRITE_PROJECTS"] = PROJECT_NAME
    return values


@pytest.fixture
def live(live_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Real Shotgun, secrets from the .env, outputs and the schema cache in tmp. Yields (sg, made) and retires `made`."""
    monkeypatch.setattr(base, "SECRETS", lambda key: live_env.get(key, ""))
    monkeypatch.setattr(base, "OUTPUTS", lambda: tmp_path / "outputs")
    monkeypatch.setenv(schema.CACHE_ENV, str(tmp_path / "cache"))
    client.clear()
    sg = client.connect(base.secret)
    made: list[dict[str, Any]] = []
    try:
        yield sg, made
    finally:
        retired = []
        for entity in reversed(made):
            try:
                if entity["type"] != "Project" and sg.delete(entity["type"], entity["id"]):
                    retired.append(f"{entity['type']} {entity['id']}")
            except Exception as e:  # noqa: BLE001 - already retired, or retired with its parent
                retired.append(f"{entity['type']} {entity['id']} (not retired now: {type(e).__name__})")
        print(f"\nlive cleanup, retired in project {PROJECT_ID}: {', '.join(retired) or 'nothing'}")
        client.clear()


def _session(name: str = "Flow Session", project: str = PROJECT_NAME) -> dict[str, Any]:
    from flow_tracking.session import FlowSession

    session = FlowSession(name=name)
    session.set_parameter_value("project", project)
    variant, text = session.execute()
    assert variant == "success", text
    return session.parameter_output_values["sg"]


def _wire(node: Any, handle: dict[str, Any], **values: Any) -> Any:
    node.set_parameter_value("sg", handle)
    for key, value in values.items():
        node.set_parameter_value(key, value)
    return node


def _track(made: list, entities: Any) -> None:
    for entity in entities if isinstance(entities, list) else [entities]:
        if isinstance(entity, dict) and entity.get("id") and not entity.get("pending"):
            made.append({"type": entity["type"], "id": entity["id"]})


def test_live_session_and_find(live) -> None:
    from flow_tracking.find import FlowFind
    from flow_tracking.session import FlowSession

    sg, _made = live
    session = FlowSession(name="s")
    session.set_parameter_value("project", PROJECT_NAME)
    text = session.load_entity_types()
    assert "entity types" in text
    handle = _session()
    assert handle["project"]["id"] == PROJECT_ID and handle["write_projects"] == [PROJECT_NAME]
    find = _wire(FlowFind(name="find"), handle, entity_type="Shot")
    assert "fields" in find.load()
    find.set_parameter_value("filters", [["sg_status_list", "in", ["wtg", "ip", "fin"]]])
    find.set_parameter_value("fields", ["code", "sg_status_list"])
    find.set_parameter_value("limit", 3)
    variant, text = find.execute()
    assert variant == "success"
    assert all("code" in e for e in find.parameter_output_values["entities"])
    find.set_parameter_value("mode", "schema")
    find.set_parameter_value("field", "sg_status_list")
    variant, text = find.execute()
    assert text.startswith("sg_status_list on Shot: status_list")


def test_live_create_update_files_batch_retire(live, tmp_path: Path) -> None:
    from flow_tracking.batch import FlowBatch
    from flow_tracking.create import FlowCreate
    from flow_tracking.files import FlowFiles
    from flow_tracking.update import FlowUpdate

    sg, made = live
    tag = f"gtn-test-{pysecrets.token_hex(3)}"
    handle = _session()

    # Create: dry run writes nothing, execute makes one Shot.
    create = _wire(FlowCreate(name="Create Shot"), handle, entity_type="Shot")
    create.load()
    create.set_parameter_value("fields", ["code", "description"])
    create.set_parameter_value("code", f"{tag}-shot")
    create.set_parameter_value("description", "made by the Flow Production Tracking live tests")
    variant, text = create.execute()
    assert variant == "warning" and create.parameter_output_values["entity"]["pending"] == "Create Shot:1"
    assert not sg.find("Shot", [["code", "is", f"{tag}-shot"]])
    create.set_parameter_value("run", "execute")
    variant, text = create.execute()
    shot = create.parameter_output_values["entity"]
    _track(made, shot)
    assert variant == "success" and shot["id"]
    assert sg.find_one("Shot", [["id", "is", shot["id"]]], ["project"])["project"]["id"] == PROJECT_ID
    # Same inputs again: reused, not made twice.
    variant, text = create.execute()
    assert text.startswith("Already made") and len(sg.find("Shot", [["code", "is", f"{tag}-shot"]])) == 1

    # A Version on the Shot.
    version_node = _wire(FlowCreate(name="Create Version"), handle, entity_type="Version", run="execute")
    version_node.load()
    version_node.set_parameter_value("fields", ["code", "entity"])
    version_node.set_parameter_value("code", f"{tag}-v001")
    version_node.set_parameter_value("entity__value", shot)
    version_node.execute()
    version = version_node.parameter_output_values["entity"]
    _track(made, version)

    # Update: old -> new in the dry run, then execute.
    update = _wire(FlowUpdate(name="Update Shot"), handle, entity_type="Shot", entity=shot)
    update.load()
    update.set_parameter_value("fields", ["description"])
    update.set_parameter_value("description", "updated by live test")
    variant, text = update.execute()
    assert "description" in text and "->" in text
    update.set_parameter_value("run", "execute")
    update.execute()
    assert sg.find_one("Shot", [["id", "is", shot["id"]]], ["description"])["description"] == "updated by live test"

    # Files: attach a small file to the Version, then download it back.
    path = tmp_path / f"{tag}.txt"
    path.write_text("griptape live test attachment\n")
    files = _wire(FlowFiles(name="Files"), handle, entity=version, file=str(path))
    variant, text = files.execute()
    assert variant == "warning" and "Dry run" in text
    files.set_parameter_value("run", "execute")
    variant, text = files.execute()
    attachment = files.parameter_output_values["attachment"]
    _track(made, attachment)
    assert variant == "success", text
    down = _wire(FlowFiles(name="Download"), handle, entity=version, mode="download", field_name="(attachment)")
    variant, text = down.execute()
    assert variant == "success" and "Saved" in text

    # Batch: a new Shot and a status change on the first, in one transaction.
    batch_create = _wire(FlowCreate(name="Batch Create"), handle, entity_type="Shot", run="batch")
    batch_create.load()
    batch_create.set_parameter_value("code", f"{tag}-batch")
    batch_create.execute()
    batch_update = _wire(FlowUpdate(name="Batch Update"), handle, entity_type="Shot", entity=shot, run="batch")
    batch_update.load()
    batch_update.set_parameter_value("fields", ["sg_status_list"])
    batch_update.set_parameter_value("sg_status_list", "ip")
    batch_update.execute()
    batch = _wire(FlowBatch(name="Batch"), handle)
    for requests in (
        batch_create.parameter_output_values["requests"],
        batch_update.parameter_output_values["requests"],
    ):
        row = batch.get_parameter_by_name("requests").add_child_parameter()
        batch.set_parameter_value(row.name, requests)
    variant, text = batch.execute()
    assert "Dry run: sg.batch with 2 requests" in text
    batch.set_parameter_value("run", "execute")
    variant, text = batch.execute()
    _track(made, batch.parameter_output_values["entities"][:1])
    assert variant == "success" and "one transaction" in text

    # Retire, then revive, through the node.
    retire = _wire(
        FlowUpdate(name="Retire"), handle, entity_type="Version", entity=version, mode="retire", run="execute"
    )
    retire.execute()
    assert not sg.find("Version", [["id", "is", version["id"]]])
    retire.set_parameter_value("mode", "revive")
    retire.set_parameter_value("run", "execute")
    retire.execute()
    assert sg.find("Version", [["id", "is", version["id"]]])


def test_live_refusals_write_nothing(live) -> None:
    from flow_tracking._kit.errors import ProjectScopeError
    from flow_tracking.create import FlowCreate

    sg, _made = live
    other = sg.find_one("Project", [["id", "is_not", PROJECT_ID], ["archived", "is", False]], ["name"])
    handle = _session()
    create = _wire(FlowCreate(name="Create"), handle, entity_type="Shot", run="execute")
    create.load()
    create.set_parameter_value("fields", ["code", "project"])
    create.set_parameter_value("code", "gtn-test-must-not-exist")
    create.set_parameter_value("project", {"type": "Project", "id": other["id"]})
    with pytest.raises(ProjectScopeError):
        create.execute()
    # A session on another project: SHOTGRID_WRITE_PROJECTS refuses every write there.
    elsewhere = _session("Elsewhere", other["name"])
    create = _wire(FlowCreate(name="Create elsewhere"), elsewhere, entity_type="Shot", run="execute")
    create.set_parameter_value("fields", ["code"])  # not loaded: code takes any value
    create.set_parameter_value("code", "gtn-test-must-not-exist")
    with pytest.raises(ProjectScopeError, match="SHOTGRID_WRITE_PROJECTS"):
        create.execute()
    assert not sg.find("Shot", [["code", "is", "gtn-test-must-not-exist"]])
