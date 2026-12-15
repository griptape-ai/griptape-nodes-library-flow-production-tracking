"""Drive a real in-process engine with the Flow Production Tracking library against the real site (`make e2e`).

    FLOW_TEST_PROJECT=<sandbox project> FLOW_TEST_PROJECT_ID=<its id> make e2e

Builds Session -> Find -> Create -> Files and Create (batch) -> Batch through engine requests, as the editor would:
values with SetParameterValueRequest, buttons with SendNodeMessageRequest, wires with CreateConnectionRequest, runs
with ResolveNodeRequest. Runs everything on dry run, then on execute in the sandbox project, then saves the
workflow and reopens it in a fresh engine to check settings, rows and wires survive. Everything it makes is named
"gtn-test-e2e-..." and retired at the end; the ids are printed.

The engine's config, data, state and workspace live in temp dirs, so ~/.config/griptape_nodes is never written.
Secrets are read from ~/.config/griptape_nodes/.env into this process's environment and never printed.
"""

import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="flow-e2e-"))
for _key, _sub in (
    ("GTN_ENGINE_CONFIG_DIR", "config"),
    ("GTN_ENGINE_DATA_DIR", "data"),
    ("GTN_ENGINE_STATE_DIR", "state"),
    ("GTN_CONFIG_WORKSPACE_DIRECTORY", "workspace"),
    ("FLOW_NODES_CACHE_DIR", "cache"),
):
    os.environ.setdefault(_key, str(_TMP / _sub))
    Path(os.environ[_key]).mkdir(parents=True, exist_ok=True)
ENV = Path.home() / ".config/griptape_nodes/.env"
for line in ENV.read_text().splitlines() if ENV.exists() else []:
    if line.startswith("SHOTGRID_") and "=" in line:
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
PROJECT = os.environ.get("FLOW_TEST_PROJECT", "").strip()
_PROJECT_ID = os.environ.get("FLOW_TEST_PROJECT_ID", "").strip()
if not PROJECT or not _PROJECT_ID.isdigit():
    sys.exit("Set FLOW_TEST_PROJECT (name) and FLOW_TEST_PROJECT_ID (id) to a sandbox project you may write in.")
PROJECT_ID = int(_PROJECT_ID)
os.environ["SHOTGRID_WRITE_PROJECTS"] = PROJECT  # writes only in the sandbox project, whatever the .env says

import asyncio  # noqa: E402
import runpy  # noqa: E402
import secrets as pysecrets  # noqa: E402
import subprocess  # noqa: E402

from griptape_nodes.retained_mode.engine import current_engine  # noqa: E402
from griptape_nodes.retained_mode.events.connection_events import (  # noqa: E402
    CreateConnectionRequest,
    ListConnectionsForNodeRequest,
)
from griptape_nodes.retained_mode.events.execution_events import ResolveNodeRequest  # noqa: E402
from griptape_nodes.retained_mode.events.flow_events import CreateFlowRequest  # noqa: E402
from griptape_nodes.retained_mode.events.library_events import RegisterLibraryFromFileRequest  # noqa: E402
from griptape_nodes.retained_mode.events.node_events import CreateNodeRequest, SendNodeMessageRequest  # noqa: E402
from griptape_nodes.retained_mode.events.parameter_events import SetParameterValueRequest  # noqa: E402
from griptape_nodes.retained_mode.events.workflow_events import SaveWorkflowRequest  # noqa: E402
from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes  # noqa: E402

LIBRARY = Path(__file__).resolve().parents[1] / "flow_production_tracking" / "griptape_nodes_library.json"
LIB_NAME = "Flow Production Tracking Library"
FAILED: list[str] = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        FAILED.append(what)


def node(name: str):  # noqa: ANN201
    return GriptapeNodes.ObjectManager().attempt_get_object_by_name(name)


def setv(engine, name: str, parameter: str, value) -> None:  # noqa: ANN001
    result = engine.handle_request(SetParameterValueRequest(node_name=name, parameter_name=parameter, value=value))
    if not result.succeeded():
        check(False, f"set {name}.{parameter}: {getattr(result, 'result_details', '')}"[:300])


def click(engine, name: str, button: str) -> None:  # noqa: ANN001
    result = engine.handle_request(
        SendNodeMessageRequest(node_name=name, optional_element_name=button, message_type="on_click", message=None)
    )
    check(result.succeeded(), f"press {name}.{button}: {node(name).status_text()[:160]}")


def wire(engine, source: str, out: str, target: str, into: str) -> None:  # noqa: ANN001
    result = engine.handle_request(
        CreateConnectionRequest(
            source_node_name=source, source_parameter_name=out, target_node_name=target, target_parameter_name=into
        )
    )
    check(result.succeeded(), f"wire {source}.{out} -> {target}.{into}")


def resolve(engine, name: str) -> bool:  # noqa: ANN001
    result = engine.handle_request(ResolveNodeRequest(node_name=name))
    return result.succeeded()


def sg_client():  # noqa: ANN201
    from flow_tracking import base, client

    return client.connect(base.secret)


def main() -> None:
    tag = f"gtn-test-e2e-{pysecrets.token_hex(3)}"
    made: list[tuple[str, int]] = []
    engine = current_engine()
    result = engine.handle_request(RegisterLibraryFromFileRequest(file_path=str(LIBRARY)))
    check(result.succeeded(), f"library registers: {getattr(result, 'result_details', '')}"[:200])
    engine.context_manager.push_workflow(workflow_name="flow_e2e")
    engine.handle_request(CreateFlowRequest(parent_flow_name=None, flow_name="ControlFlow_1", set_as_new_context=True))
    nodes = {
        "session": "FlowSession",
        "find": "FlowFind",
        "create": "FlowCreate",
        "files": "FlowFiles",
        "bcreate": "FlowCreate",
        "batch": "FlowBatch",
    }
    for name, node_type in nodes.items():
        made_node = engine.handle_request(
            CreateNodeRequest(node_type=node_type, specific_library_name=LIB_NAME, node_name=name)
        )
        check(made_node.succeeded(), f"create {node_type} as {name}")
    try:
        build_and_run(engine, tag, made)
    finally:
        cleanup(made)
    if FAILED:
        print(f"{len(FAILED)} checks failed")
        sys.exit(1)


def build_and_run(engine, tag: str, made: list[tuple[str, int]]) -> None:  # noqa: ANN001, PLR0915
    sg = sg_client()
    for target in ("find", "create", "files", "bcreate", "batch"):
        wire(engine, "session", "sg", target, "sg")
    setv(engine, "session", "project", PROJECT)
    click(engine, "session", "load_entity_types")
    check(PROJECT in node("session").choices_of("project"), "Session lists the site's projects")
    handle = node("find").get_parameter_value("sg")
    check(
        isinstance(handle, dict) and (handle.get("project") or {}).get("id") == PROJECT_ID,
        "edit time: Find got the session's project before any run",
    )
    check("Shot" in node("find").choices_of("entity_type"), "Find lists the project's entity types")

    # Find: the first Shot in the project.
    setv(engine, "find", "entity_type", "Shot")
    click(engine, "find", "load_from_flow")
    options = node("find").get_parameter_by_name("filters").ui_options
    check(
        bool(options.get("fields")) and "status_list" in options.get("operators", {}),
        "FilterBuilder got fields and operators",
    )
    setv(engine, "find", "filters", [["sg_status_list", "is_not", "omt"]])
    setv(engine, "find", "fields", ["code"])
    setv(engine, "find", "first_only", True)

    # Create: a Version on that Shot.
    setv(engine, "create", "entity_type", "Version")
    click(engine, "create", "load_from_flow")
    setv(engine, "create", "fields", ["code", "entity", "description"])
    check(node("create").get_parameter_by_name("entity__value") is not None, "Create: Version.entity has its own pin")
    setv(engine, "create", "code", f"{tag}-v001")
    setv(engine, "create", "description", "Flow Production Tracking engine e2e")
    wire(engine, "find", "entity", "create", "entity__value")

    # Files: attach a small file to the new Version.
    upload = Path(os.environ["GTN_CONFIG_WORKSPACE_DIRECTORY"]) / f"{tag}.txt"
    upload.write_text("griptape e2e attachment\n")
    wire(engine, "create", "entity", "files", "entity")
    setv(engine, "files", "file", str(upload))

    # Create (batch) -> Batch.
    setv(engine, "bcreate", "entity_type", "Shot")
    click(engine, "bcreate", "load_from_flow")
    setv(engine, "bcreate", "code", f"{tag}-batch")
    setv(engine, "bcreate", "run", "batch")
    row = node("batch").get_parameter_by_name("requests").add_child_parameter()
    wire(engine, "bcreate", "requests", "batch", row.name)

    # Dry run everything.
    check(
        resolve(engine, "files"), f"dry run: Session -> Find -> Create -> Files ({node('files').status_text()[:120]})"
    )
    check(node("find").parameter_output_values.get("count") == 1, "Find found a Shot (first only)")
    check(
        node("create").status_text().startswith(f"Dry run: 1 sg.create call on Version in {PROJECT}"),
        f"Create dry run: {node('create').status_text()[:140]}",
    )
    check(
        node("files").status_text().startswith("Dry run, after create"),
        f"Files dry run: {node('files').status_text()[:140]}",
    )
    check(resolve(engine, "batch"), f"dry run: Create (batch) -> Batch ({node('batch').status_text()[:120]})")
    check(node("batch").status_text().startswith("Dry run: sg.batch with 1 request"), "Batch dry run")
    check(not sg.find("Version", [["code", "is", f"{tag}-v001"]]), "dry run wrote nothing")

    # Execute.
    for name in ("create", "files", "batch"):
        setv(engine, name, "run", "execute")
    ok = resolve(engine, "files")
    version = node("create").parameter_output_values.get("entity") or {}
    if version.get("id"):
        made.append(("Version", version["id"]))
    attachment = node("files").parameter_output_values.get("attachment") or {}
    if isinstance(attachment, dict) and attachment.get("id"):
        made.append(("Attachment", attachment["id"]))
    check(ok and bool(version.get("id")), f"execute: Create made {version.get('type')} {version.get('id')}")
    check(bool(attachment), f"execute: Files attached {attachment} ({node('files').status_text()[:120]})")
    row_ = sg.find_one("Version", [["id", "is", version.get("id") or 0]], ["project", "entity"]) or {}
    check((row_.get("project") or {}).get("id") == PROJECT_ID, "the Version is in the sandbox project")
    ok = resolve(engine, "batch")
    batch_entities = node("batch").parameter_output_values.get("entities") or []
    for entity in batch_entities:
        if isinstance(entity, dict) and entity.get("id"):
            made.append((entity["type"], entity["id"]))
    check(ok and len(batch_entities) == 1, f"execute: Batch made {batch_entities}")
    records = list((Path(os.environ["GTN_CONFIG_WORKSPACE_DIRECTORY"])).rglob("tracker_changes/*.jsonl"))
    check(bool(records), f"change records written: {[r.name for r in records]}")

    # Save and reopen.
    saved = engine.handle_request(SaveWorkflowRequest(file_name="flow_e2e"))
    check(saved.succeeded(), "save the workflow")
    if saved.succeeded():
        reopened = subprocess.run(
            [sys.executable, __file__, "--reopen", saved.file_path, row.name],
            capture_output=True,
            text=True,
            env={**os.environ},
            check=False,
        )
        print("\n".join(line for line in reopened.stdout.splitlines() if line.startswith(("PASS", "FAIL"))))
        if reopened.returncode:
            FAILED.append("reopen")
            print(reopened.stderr[-3000:])


def cleanup(made: list[tuple[str, int]]) -> None:
    if not made:
        print("cleanup: nothing to retire")
        return
    sg = sg_client()
    retired = []
    for entity_type, entity_id in reversed(made):
        try:
            sg.delete(entity_type, entity_id)
            retired.append(f"{entity_type} {entity_id}")
        except Exception as e:  # noqa: BLE001
            retired.append(f"{entity_type} {entity_id} (not retired: {type(e).__name__})")
    print(f"cleanup, retired in project {PROJECT_ID}: {', '.join(retired)}")


def reopen(path: str, batch_row: str) -> None:
    """Load the saved workflow in a fresh engine, as opening it in the editor does."""
    engine = current_engine()
    engine.handle_request(RegisterLibraryFromFileRequest(file_path=str(LIBRARY)))
    engine.context_manager.push_workflow(workflow_name="flow_e2e_reopened")
    workflow = runpy.run_path(path, run_name="saved_workflow")
    asyncio.run(workflow["build_workflow"]())
    create = node("create")
    check(create is not None, "reopen: Create is back")
    if create is None:
        sys.exit(1)
    check(create.get_parameter_value("entity_type") == "Version", "reopen: Create is still on Version")
    check(
        create.get_parameter_value("fields") == ["code", "entity", "description"],
        f"reopen: Create's picks survived ({create.get_parameter_value('fields')})",
    )
    names = [p.name for p in create.parameters]
    check(
        all(names.count(n) == 1 for n in ("code", "entity__value", "description")),
        f"reopen: Create's value rows are back once each ({[n for n in names if n in ('code', 'entity__value', 'description')]})",
    )
    check(str(create.get_parameter_value("code") or "").endswith("-v001"), "reopen: Create's typed code survived")
    check(create.get_parameter_value("run") == "execute", "reopen: Create's run setting survived")
    incoming = [
        (c.source_node_name, c.source_parameter_name, c.target_parameter_name)
        for c in getattr(
            engine.handle_request(ListConnectionsForNodeRequest(node_name="create")), "incoming_connections", []
        )
    ]
    check(
        ("find", "entity", "entity__value") in incoming,
        f"reopen: find.entity -> create.entity__value wire ({incoming})",
    )
    check(("session", "sg", "sg") in incoming, "reopen: session.sg -> create.sg wire")
    batch = node("batch")
    rows = batch.get_parameter_by_name("requests").get_child_parameters()
    check(len(rows) == 1, f"reopen: Batch has its one requests row ({[r.name for r in rows]})")
    incoming = [
        (c.source_node_name, c.source_parameter_name)
        for c in getattr(
            engine.handle_request(ListConnectionsForNodeRequest(node_name="batch")), "incoming_connections", []
        )
    ]
    check(("bcreate", "requests") in incoming, f"reopen: bcreate.requests -> batch wire ({incoming})")
    check(
        node("find").get_parameter_value("filters") == [["sg_status_list", "is_not", "omt"]],
        "reopen: Find's filters survived",
    )
    check(node("session").get_parameter_value("project") == PROJECT, "reopen: Session kept its project")
    check(node("bcreate").get_parameter_value("run") == "batch", "reopen: batch Create kept run = batch")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--reopen":
        reopen(sys.argv[2], sys.argv[3])
    else:
        main()
