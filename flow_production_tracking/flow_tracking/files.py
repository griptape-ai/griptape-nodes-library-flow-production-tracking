"""Flow Files: upload (`sg.upload`, or `sg.upload_thumbnail` for an image field) and download
(`sg.download_attachment`).

- field_name lists the type's `url` and `image` fields, plus "(attachment)": a file attached to the record (a Note's
  attachments, for example), not stored in a field.
- upload has dry run and execute. execute refuses a pending entity, naming the node that has to execute first. An
  `image` field replaces the record's thumbnail, which can't be undone through the API, so execute saves the old image
  into the project's outputs first. Uploading to a Note can email its addressees; the dry run names them.
- download reads, so it needs no dry run: files are saved into the project's outputs, under flow_downloads.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from flow_tracking import base
from flow_tracking._kit.errors import WriteRefused
from flow_tracking._kit.models import FieldKind
from flow_tracking._kit.pending import is_pending, pending_node, require_real
from flow_tracking._kit.run import RunMode
from flow_tracking.base import FlowNode, Planned
from flow_tracking.create import has_project_field
from flow_tracking.labels import LABELS
from flow_tracking.values import call_text, is_entity, label, plural, short, to_entity
from griptape_nodes.exe_types.core_types import Parameter, ParameterMode
from griptape_nodes.exe_types.param_types.parameter_string import ParameterString

MODES = ("upload", "download")
OFFERED = (RunMode.DRY, RunMode.NOW)
ATTACHMENT = "(attachment)"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".exr", ".tga"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".avi", ".mkv", ".m4v"}
DOWNLOADS = "flow_downloads"


def location_of(value: Any) -> str:
    """Where a wired-in file lives: a path, a URL, an artifact's value, or a file dict's path."""
    if isinstance(value, Mapping):
        value = value.get("path") or value.get("value") or value.get("url") or ""
    raw = getattr(value, "value", value)
    if isinstance(raw, bytes | bytearray):
        return ""
    return str(raw or "").strip()


def file_name(location: str) -> str:
    return location.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "file"


def local_path(value: Any) -> Path:
    """A local file for a wired-in file: a path as is, anything else (a URL, the editor's static files) fetched."""
    location = location_of(value)
    if location.startswith("file://"):
        location = location[7:]
    if location and Path(location).expanduser().is_file():
        return Path(location).expanduser()
    raw = getattr(value, "value", None)
    if isinstance(raw, bytes | bytearray):
        data = bytes(raw)
        name = getattr(value, "name", None) or "upload.bin"
    elif location:
        from griptape_nodes.files.file import File

        data = File(location).read_bytes()
        name = file_name(location)
    else:
        raise RuntimeError(f"file must be a path, a URL or a file artifact, got {short(value)}.")
    target = Path(tempfile.mkdtemp(prefix="flow-upload-")) / name
    target.write_bytes(data)
    return target


def source_key(value: Any, path: Path) -> str:
    """What re-run memory fingerprints for a wired-in file, so a re-run matches only when the file is unchanged.

    A local path is the path with its size and modification time: a new render written over the same file uploads
    again, without reading a multi-gigabyte movie on every run (the rule make and rsync use). A URL, artifact or bytes
    (fetched into a fresh temp dir each run by `local_path`) is its content hash.
    """
    location = location_of(value)
    if location.startswith("file://"):
        location = location[7:]
    if location and Path(location).expanduser() == path:
        stat = path.stat()
        return f"{path}|{stat.st_size}|{stat.st_mtime_ns}"
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def size_text(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def artifact_for(path: Path) -> Any:
    """Images and videos come out as artifacts the standard library's nodes take; other files as their path."""
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        from griptape.artifacts import ImageUrlArtifact

        return ImageUrlArtifact(str(path))
    if ext in VIDEO_EXT:
        from griptape.artifacts import VideoUrlArtifact

        return VideoUrlArtifact(str(path))
    return str(path)


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "file"


class FlowFiles(FlowNode):
    """Upload files into Flow Production Tracking records, or download them into the project."""

    def __init__(self, name: str, metadata: dict[Any, Any] | None = None) -> None:
        super().__init__(name, metadata)
        self.add_session_input()
        self.add_choice(
            "mode", MODES, "upload", "upload: sg.upload / sg.upload_thumbnail. download: sg.download_attachment."
        )
        self.add_parameter(
            Parameter(
                name="entity",
                type="json",
                input_types=["json", "dict", "list", "str", "any"],
                default_value=None,
                tooltip="The record the file goes into or comes from: an entity from Find or Create, or Type:id.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                ui_options={"placeholder_text": "wire an entity, or type Version:7021"},
            )
        )
        self.add_parameter(
            Parameter(
                name="file",
                type="any",
                input_types=["any"],
                default_value=None,
                tooltip="upload: a path, a URL, or an image or video from another node. A list needs one per item. "
                "As an output: the downloaded file (an image or video artifact when it is one), or the file sent.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY, ParameterMode.OUTPUT},
            )
        )
        self.add_choice(
            "field_name",
            [ATTACHMENT, "image", "sg_uploaded_movie"],
            ATTACHMENT,
            "The url or image field, or (attachment) for a file attached to the record. image uses upload_thumbnail.",
            custom=True,
        )
        self.add_parameter(
            ParameterString(
                name="display_name",
                default_value="",
                tooltip="upload: the name Flow Production Tracking shows for the file. Empty: the file name.",
                allow_output=False,
                placeholder_text="file name",
            )
        )
        self.add_write_group(OFFERED)
        self.add_output("attachment", "upload: the Attachment made (the first, when there are several).", "json")
        self.add_output("attachments", "upload: every Attachment made. download: the Attachments read.", "list")
        self.finish_init()
        self._apply_mode()

    def emit_attachments(self, attachments: list[Any]) -> None:
        self.emit("attachment", attachments[0] if attachments else None)
        self.emit("attachments", attachments)

    def _mode(self) -> str:
        mode = str(self.get_parameter_value("mode") or "upload")
        return mode if mode in MODES else "upload"

    def _apply_mode(self) -> None:
        upload = self._mode() == "upload"
        for name in ("display_name",):
            (self.show_parameter_by_name if upload else self.hide_parameter_by_name)(name)
        group = self.get_group_by_name_or_element_id(base.WRITE_GROUP)
        if group is not None:
            group.update_ui_options_key("hide", not upload)

    def _refresh_fields(self) -> None:
        """field_name offers the url and image fields of the entity's type, when some node has loaded it."""
        entities = self._entities()
        entity_type = next((str(e["type"]) for e in entities if isinstance(e, Mapping) and e.get("type")), "")
        spec, _ = self.cached_type(entity_type) if entity_type else (None, "")
        if spec is None:
            return
        codes = [c for c, f in spec.fields.items() if f.kind is FieldKind.FILE]
        self.set_choices("field_name", [ATTACHMENT, *sorted(set(codes))])

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if self._building:
            return
        if parameter.name == "mode":
            self._apply_mode()
        elif parameter.name in ("entity", "sg"):
            self._refresh_fields()

    def _entities(self) -> list[Any]:
        value = to_entity(self.get_parameter_value("entity"))
        items = value if isinstance(value, list) else [value]
        return [to_entity(v) for v in items if v not in (None, "")]

    def _field(self) -> str | None:
        field = str(self.get_parameter_value("field_name") or "").strip()
        return None if field in ("", ATTACHMENT) else field

    # ---- running -------------------------------------------------------------------------------------------------

    def execute(self) -> tuple[str, str]:
        handle = self.require_handle()
        entities = self._entities()
        if not entities:
            raise RuntimeError("Wire the record into entity, or type Type:id.")
        for entity in entities:
            if not (is_entity(entity) or is_pending(entity)):
                raise RuntimeError(
                    f"entity must be a Flow Production Tracking entity (type and id) or Type:id, got {short(entity)}."
                )
        if self._mode() == "download":
            return self._download(entities)
        return self._upload(handle, entities)

    def _read(self, items: list[dict[str, Any]], fields: list[str]) -> dict[tuple[str, Any], dict[str, Any]]:
        """One sg.find per entity type for the records' project and the fields the preview needs."""
        by_type: dict[str, set[Any]] = {}
        for item in items:
            entity = item["entity"]
            if not is_pending(entity):
                by_type.setdefault(str(entity["type"]), set()).add(entity["id"])
        found: dict[tuple[str, Any], dict[str, Any]] = {}
        sg = self.sg()
        for entity_type, ids in by_type.items():
            spec, _ = self.cached_type(entity_type)
            wanted = [f for f in fields if spec is None or f in spec.fields]
            if entity_type == "Note":
                wanted += ["addressings_to", "addressings_cc"]
            rows = sg.find(entity_type, [["id", "in", sorted(ids)]], list(dict.fromkeys(["project", *wanted]))) or []
            for row in rows:
                found[(entity_type, row["id"])] = row
            missing = sorted(ids - {row["id"] for row in rows})
            if missing:
                raise RuntimeError(f"No {entity_type} {', '.join(map(str, missing))} (retired, or not visible).")
        return found

    def _upload(self, handle: dict[str, Any], entities: list[Any]) -> tuple[str, str]:
        run = self.run_mode(OFFERED)
        guard = self.guard(run, handle)
        files = self.get_parameter_value("file")
        if files in (None, "", []):
            raise RuntimeError("Wire the file to upload into file.")
        items = guard.expand(
            {"entity": entities, "file": files},
            ["entity", "file"],
            one_per_item=bool(self.get_parameter_value("one_per_item")),
            noun="uploads",
        )
        field = self._field()
        thumbnail = field == "image"
        display = str(self.get_parameter_value("display_name") or "").strip() or None
        rows = self._read(items, ["image"] if thumbnail else [])
        notes: list[str] = []
        try:
            guard.check_project()
            for item in items:
                entity = item["entity"]
                entity_type = str(entity["type"])
                row = rows.get((entity_type, entity.get("id"))) or {}
                has_project = has_project_field(self.cached_type(entity_type)[0], entity_type)
                guard.check_record(entity_type, entity.get("id"), row.get("project"), has_project=has_project)
        except WriteRefused as e:
            if run is not RunMode.DRY:
                raise
            notes.append(f"{LABELS.now} would be refused: {e}")
        if thumbnail:
            notes.append(
                "image replaces the record's thumbnail, which can't be undone; execute saves the old one first."
            )
        people = sorted(
            {
                label(p)
                for row in rows.values()
                for p in (row.get("addressings_to") or []) + (row.get("addressings_cc") or [])
            }
        )
        if people:
            notes.append(f"Uploading to a Note can make Flow Production Tracking email {', '.join(people)}.")
        elif any(item["entity"].get("type") == "Note" and is_pending(item["entity"]) for item in items):
            notes.append("Uploading to a Note can make Flow Production Tracking email its addressees.")
        method = "sg.upload_thumbnail" if thumbnail else "sg.upload"
        calls = []
        for item in items:
            entity = item["entity"]
            entity_id = f"<id from {pending_node(entity)}>" if is_pending(entity) else entity["id"]
            name = file_name(location_of(item["file"]))
            if thumbnail:
                calls.append(call_text(method, entity["type"], entity_id, name))
            else:
                calls.append(call_text(method, entity["type"], entity_id, name, field_name=field, display_name=display))
        where = f"to {field}" if field else "as attachments"
        if run is RunMode.DRY:
            after = sorted({pending_node(i["entity"]) or "" for i in items if is_pending(i["entity"])} - {""})
            limit = guard.limit_note(len(items), "uploads")
            tail = " ".join([*notes, *([limit] if limit else [])])
            head = f"Dry run{f', after {chr(44).join(after)}' if after else ''}: {plural(len(items), 'upload')} {where}"
            targets = ", ".join(label(i["entity"]) for i in items[:3])
            self.set_calls("\n".join(calls))
            self.emit_attachments([])
            self.emit("file", None)
            runs_once = f" Runs once {', '.join(after)} has executed." if after else ""
            return "warning", f"{head} on {targets}.{runs_once}{f' {tail}' if tail else ''}"
        for item in items:
            require_real(item["entity"], input_name="entity", labels=LABELS)
        sg = self.sg()
        paths = [local_path(item["file"]) for item in items]

        def make(item: dict[str, Any], path: Path) -> Planned:
            entity = item["entity"]
            entity_type, entity_id = str(entity["type"]), entity["id"]
            row = rows.get((entity_type, entity_id)) or {}

            def call() -> Any:
                if thumbnail:
                    self._save_old_thumbnail(sg, entity_type, entity_id, row.get("image"))
                    return sg.upload_thumbnail(entity_type, entity_id, str(path))
                return sg.upload(entity_type, entity_id, str(path), field_name=field, display_name=display)

            return Planned(
                entity_type=entity_type,
                ids=[{"type": entity_type, "id": entity_id}],
                old={"image": row.get("image")} if thumbnail else None,
                new={"file": path.name, "field_name": field or ATTACHMENT, "size": size_text(path)},
                call=call,
                result_ids=lambda result: [{"type": "Attachment", "id": result}] if isinstance(result, int) else [],
            )

        result = self.write_now(
            handle=handle,
            guard=guard,
            call=method,
            inputs={
                "items": [
                    {"entity": {"type": i["entity"]["type"], "id": i["entity"]["id"]}, "file": source_key(i["file"], p)}
                    for i, p in zip(items, paths, strict=True)
                ],
                "field_name": field,
                "display_name": display,
            },
            planned=[make(item, path) for item, path in zip(items, paths, strict=True)],
        )
        self.set_calls("\n".join(calls))
        if result.reuse is not None:
            self.emit_attachments(list(result.reuse.entities))
            return "success", result.reuse.message("write again")
        attachments = [{"type": "Attachment", "id": r} for r in result.results if isinstance(r, int)]
        self.emit_attachments(attachments)
        self.emit("file", [str(p) for p in paths] if len(paths) > 1 else str(paths[0]))
        sizes = ", ".join(f"{p.name} ({size_text(p)})" for p in paths[:3])
        return "success", f"Executed {plural(len(paths), method)} {where}: {sizes}. Change record: {result.record}."

    def _save_old_thumbnail(self, sg: Any, entity_type: str, entity_id: Any, url: Any) -> None:
        """Keep the image a thumbnail upload replaces: the API can't bring it back."""
        if not isinstance(url, str) or not url.startswith("http"):
            return
        folder = base.OUTPUTS() / DOWNLOADS / "replaced_thumbnails"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{entity_type}_{entity_id}_{file_name(url)}"
        try:
            sg.download_attachment({"url": url}, file_path=str(target))
        except Exception:  # noqa: BLE001, S110 - best effort; the change record still holds the old url
            pass

    def _download(self, entities: list[Any]) -> tuple[str, str]:
        for entity in entities:
            require_real(entity, input_name="entity", labels=LABELS)
        field = self._field()
        sg = self.sg()
        folder = base.OUTPUTS() / DOWNLOADS
        folder.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []
        attachments: list[Any] = []
        calls: list[str] = []
        for entity in entities:
            entity_type, entity_id = str(entity["type"]), entity["id"]
            if field is None:
                found = (
                    sg.find(
                        "Attachment",
                        [["attachment_links", "is", {"type": entity_type, "id": entity_id}]],
                        ["this_file", "filename"],
                    )
                    or []
                )
                targets = [
                    (a, a.get("filename") or (a.get("this_file") or {}).get("name") or f"attachment_{a['id']}")
                    for a in found
                ]
            else:
                row = sg.find_one(entity_type, [["id", "is", entity_id]], [field]) or {}
                value = row.get(field)
                if not value:
                    continue
                if isinstance(value, str):
                    targets = [({"url": value}, file_name(value))]
                else:
                    targets = [(value, value.get("name") or file_name(str(value.get("url") or "file")))]
            for attachment, name in targets:
                target = folder / f"{entity_type}_{entity_id}_{safe_name(str(name))}"
                calls.append(call_text("sg.download_attachment", attachment, file_path=str(target)))
                sg.download_attachment(attachment, file_path=str(target))
                saved.append(target)
                if isinstance(attachment, Mapping) and attachment.get("id"):
                    attachments.append({"type": "Attachment", "id": attachment["id"]})
        self.set_calls("\n".join(calls))
        self.emit_attachments(attachments)
        if not saved:
            self.emit("file", None)
            what = f"in {field}" if field else "attached"
            return "warning", f"No file {what} on {', '.join(label(e) for e in entities[:3])}."
        artifacts = [artifact_for(p) for p in saved]
        self.emit("file", artifacts[0] if len(artifacts) == 1 else artifacts)
        sizes = ", ".join(f"{p.name} ({size_text(p)})" for p in saved[:3])
        return "success", f"Saved {plural(len(saved), 'file')} to {folder}: {sizes}."
