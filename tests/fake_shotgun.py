"""A small in-memory Shotgun for the node tests: the calls the nodes make, logged, with a schema like a real site's.

It understands the filters the nodes send ("id in", "is" on fields and entities, "project is", "attachment_links is",
"in"), not the whole sg.find language. Every call is appended to `calls` as (method, args, kwargs).
"""

from __future__ import annotations

import copy
import itertools
import types
from pathlib import Path
from typing import Any


def field(
    data_type: str, name: str, *, mandatory: bool = False, editable: bool = True, visible: bool = True, **props: Any
):
    properties = {key: {"value": value, "editable": False} for key, value in props.items()}
    return {
        "name": {"value": name, "editable": True},
        "data_type": {"value": data_type, "editable": False},
        "editable": {"value": editable, "editable": False},
        "mandatory": {"value": mandatory, "editable": False},
        "visible": {"value": visible, "editable": False},
        "properties": properties,
    }


STATUS = {
    "valid_values": ["wtg", "ip", "fin"],
    "display_values": {"wtg": "Waiting", "ip": "In Progress", "fin": "Final"},
}

SCHEMA: dict[str, dict[str, Any]] = {
    "Project": {"name": field("text", "Project Name", mandatory=True), "id": field("number", "Id", editable=False)},
    "Shot": {
        "id": field("number", "Id", editable=False),
        "code": field("text", "Shot Code", mandatory=True),
        "description": field("text", "Description"),
        "sg_status_list": field("status_list", "Status", default_value="wtg", **STATUS),
        "sg_cut_in": field("number", "Cut In"),
        "sg_sequence": field("entity", "Sequence", valid_types=["Sequence"]),
        "assets": field("multi_entity", "Assets", valid_types=["Asset"]),
        "project": field("entity", "Project", valid_types=["Project"]),
        "image": field("image", "Thumbnail"),
        "created_at": field("date_time", "Date Created", editable=False),
        "open_notes_count": field("summary", "Open Notes", editable=False),
        "sg_secret": field("text", "Hidden", visible=False),
    },
    "Version": {
        "id": field("number", "Id", editable=False),
        "code": field("text", "Version Name", mandatory=True),
        "entity": field("entity", "Link", valid_types=["Shot", "Asset"]),
        "sg_status_list": field("status_list", "Status", **STATUS),
        "sg_uploaded_movie": field("url", "Uploaded Movie"),
        "image": field("image", "Thumbnail"),
        "project": field("entity", "Project", valid_types=["Project"]),
        "description": field("text", "Description"),
        "sg_task": field("entity", "Task", valid_types=["Task"]),
        "created_at": field("date_time", "Date Created", editable=False),
    },
    "Playlist": {
        "id": field("number", "Id", editable=False),
        "code": field("text", "Playlist Name", mandatory=True),
        "versions": field("multi_entity", "Versions", valid_types=["Version"]),
        "project": field("entity", "Project", valid_types=["Project"]),
    },
    "PlaylistVersionConnection": {
        "id": field("number", "Id", editable=False),
        "playlist": field("entity", "Playlist", valid_types=["Playlist"]),
        "version": field("entity", "Version", valid_types=["Version"]),
        "sg_sort_order": field("float", "Sort Order"),
    },
    "Sequence": {
        "id": field("number", "Id", editable=False),
        "code": field("text", "Sequence Name", mandatory=True),
        "project": field("entity", "Project", valid_types=["Project"]),
    },
    "Note": {
        "id": field("number", "Id", editable=False),
        "subject": field("text", "Subject"),
        "content": field("text", "Body"),
        "note_links": field("multi_entity", "Links", valid_types=["Shot", "Version"]),
        "tasks": field("multi_entity", "Tasks", valid_types=["Task"]),
        "sg_status_list": field("status_list", "Status", valid_values=["opn", "clsd"]),
        "addressings_to": field("multi_entity", "To", valid_types=["HumanUser"]),
        "addressings_cc": field("multi_entity", "Cc", valid_types=["HumanUser"]),
        "project": field("entity", "Project", valid_types=["Project"]),
    },
    "Task": {
        "id": field("number", "Id", editable=False),
        "content": field("text", "Task Name", mandatory=True),
        "entity": field("entity", "Link", valid_types=["Shot", "Asset"]),
        "sg_status_list": field("status_list", "Status", **STATUS),
        "step": field("entity", "Pipeline Step", valid_types=["Step"]),
        "task_assignees": field("multi_entity", "Assigned To", valid_types=["HumanUser", "Group"]),
        "project": field("entity", "Project", valid_types=["Project"]),
    },
    "Asset": {"id": field("number", "Id"), "code": field("text", "Asset Name"), "project": field("entity", "Project")},
    "Attachment": {
        "id": field("number", "Id"),
        "this_file": field("url", "File"),
        "filename": field("text", "File Name"),
        "attachment_links": field("multi_entity", "Links"),
    },
    "CustomEntity01": {"id": field("number", "Id"), "code": field("text", "Set Name")},
}
ENTITY_TYPES = {
    "Shot": {"name": {"value": "Shot"}, "visible": {"value": True}},
    "Version": {"name": {"value": "Version"}, "visible": {"value": True}},
    "Note": {"name": {"value": "Note"}, "visible": {"value": True}},
    "Task": {"name": {"value": "Task"}, "visible": {"value": True}},
    "CustomEntity01": {"name": {"value": "Set"}, "visible": {"value": True}},
    "CustomEntity02": {"name": {"value": "CustomEntity02"}, "visible": {"value": False}},
}

DEMO = {"type": "Project", "id": 101, "name": "Demo"}
OTHER = {"type": "Project", "id": 99, "name": "Other"}


def _key(value: Any) -> Any:
    if isinstance(value, dict) and "type" in value and "id" in value:
        return (value["type"], value["id"])
    return value


class FakeShotgun:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.ids = itertools.count(5000)
        self.records: dict[str, dict[int, dict[str, Any]]] = {}
        self.retired: set[tuple[str, int]] = set()
        self.files: dict[int, bytes] = {}
        self.fail_on: str | None = None  # method name that raises once
        self.server_info = {"version": [8, 91, 0]}
        self.config = types.SimpleNamespace(records_per_page=500)  # api_max_entities_per_page
        self.add("Project", 101, name="Demo", archived=False)
        self.add("Project", 99, name="Other", archived=False)

    # -- helpers for tests

    def add(self, entity_type: str, entity_id: int | None = None, **data: Any) -> dict[str, Any]:
        entity_id = entity_id or next(self.ids)
        record = {"type": entity_type, "id": entity_id, **data}
        self.records.setdefault(entity_type, {})[entity_id] = record
        return {"type": entity_type, "id": entity_id}

    def row(self, entity_type: str, entity_id: int) -> dict[str, Any]:
        """The stored record, which must exist."""
        found = self.get(entity_type, entity_id)
        assert found is not None, f"no {entity_type} {entity_id}"
        return found

    def get(self, entity_type: str, entity_id: int) -> dict[str, Any] | None:
        return self.records.get(entity_type, {}).get(entity_id)

    def count(self, method: str) -> int:
        return sum(1 for c in self.calls if c[0] == method)

    def _log(self, method: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((method, copy.deepcopy(args), copy.deepcopy(kwargs)))
        if self.fail_on == method:
            self.fail_on = None
            raise RuntimeError(f"fake {method} failure")

    # -- reading

    def _match(self, record: dict[str, Any], flt: Any) -> bool:
        if isinstance(flt, dict):
            results = [self._match(record, f) for f in flt.get("filters", [])]
            return all(results) if flt.get("filter_operator", "all") == "all" else any(results)
        code, op, value = flt
        have = record.get(code)
        if op == "is":
            if isinstance(have, list):
                return _key(value) in [_key(v) for v in have]
            return _key(have) == _key(value)
        if op == "is_not":
            return _key(have) != _key(value)
        if op == "in":
            wanted = [_key(v) for v in value]
            if isinstance(have, list):
                return any(_key(h) in wanted for h in have)
            return _key(have) in wanted
        if op == "not_in":
            return _key(have) not in [_key(v) for v in value]
        if op == "contains":
            return str(value) in str(have or "")
        if op == "greater_than":
            return have is not None and have > value
        if op == "less_than":
            return have is not None and have < value
        return True

    def _rows(self, entity_type, filters, fields, order, filter_operator, limit, retired_only):
        rows = []
        for record in self.records.get(entity_type, {}).values():
            retired = (entity_type, record["id"]) in self.retired
            if retired != bool(retired_only):
                continue
            checks = [self._match(record, f) for f in filters]
            if not filters or (all(checks) if (filter_operator or "all") == "all" else any(checks)):
                row = {"type": entity_type, "id": record["id"]}
                row.update({f: copy.deepcopy(record.get(f)) for f in fields or []})
                rows.append(row)
        for o in reversed(order or []):
            name = o["field_name"]
            rows.sort(key=lambda r, n=name: (r.get(n) is None, r.get(n)), reverse=o.get("direction") == "desc")
        return rows[:limit] if limit else rows

    def find(
        self, entity_type, filters, fields=None, order=None, filter_operator=None, limit=0, retired_only=False, **kw
    ):
        self._log(
            "find",
            entity_type,
            filters,
            fields,
            order=order,
            filter_operator=filter_operator,
            limit=limit,
            retired_only=retired_only,
            page=kw.get("page"),
        )
        page = kw.get("page")
        if page and limit:
            # Like shotgun_api3: limit is the page size only up to records_per_page, else pages are that size.
            size = limit if limit <= self.config.records_per_page else self.config.records_per_page
            rows = self._rows(entity_type, filters, fields, order, filter_operator, 0, retired_only)
            return rows[(page - 1) * size : page * size]
        return self._rows(entity_type, filters, fields, order, filter_operator, limit, retired_only)

    def find_one(self, entity_type, filters, fields=None, order=None, filter_operator=None, retired_only=False, **kw):
        self._log("find_one", entity_type, filters, fields, order=order, filter_operator=filter_operator)
        rows = self._rows(entity_type, filters, fields, order, filter_operator, 0, retired_only)
        return rows[0] if rows else None

    def schema_field_read(self, entity_type, field_name=None, project_entity=None):
        self._log("schema_field_read", entity_type, field_name, project_entity=project_entity)
        fields = copy.deepcopy(SCHEMA.get(entity_type, {}))
        return {field_name: fields[field_name]} if field_name else fields

    def schema_entity_read(self, project_entity=None):
        self._log("schema_entity_read", project_entity=project_entity)
        return copy.deepcopy(ENTITY_TYPES)

    # -- writing

    def create(self, entity_type, data, return_fields=None):
        self._log("create", entity_type, data, return_fields)
        ref = self.add(entity_type, **copy.deepcopy(data))
        out = {**ref, **copy.deepcopy(data)}
        for f in return_fields or []:
            out.setdefault(f, None)
        return out

    def update(self, entity_type, entity_id, data, multi_entity_update_modes=None):
        self._log("update", entity_type, entity_id, data, multi_entity_update_modes=multi_entity_update_modes)
        record = self.records[entity_type][entity_id]
        for code, value in data.items():
            mode = (multi_entity_update_modes or {}).get(code, "set")
            if isinstance(value, list) and mode != "set":
                have = list(record.get(code) or [])
                keys = [_key(v) for v in have]
                if mode == "add":
                    have += [v for v in value if _key(v) not in keys]
                else:
                    drop = {_key(v) for v in value}
                    have = [v for v in have if _key(v) not in drop]
                record[code] = have
            else:
                record[code] = copy.deepcopy(value)
        self._sync_playlist(entity_type, record)
        return {"type": entity_type, "id": entity_id, **copy.deepcopy(data)}

    def _sync_playlist(self, entity_type: str, record: dict[str, Any]) -> None:
        """Like Flow Production Tracking: a Playlist's versions are PlaylistVersionConnection records, made with no sort order."""
        if entity_type != "Playlist":
            return
        conns = self.records.setdefault("PlaylistVersionConnection", {})
        have = {
            _key(c["version"]): cid for cid, c in conns.items() if _key(c["playlist"]) == ("Playlist", record["id"])
        }
        wanted = [_key(v) for v in record.get("versions") or []]
        for key, cid in have.items():
            if key not in wanted:
                del conns[cid]
        for v in record.get("versions") or []:
            if _key(v) not in have:
                self.add(
                    "PlaylistVersionConnection",
                    playlist={"type": "Playlist", "id": record["id"]},
                    version={"type": v["type"], "id": v["id"]},
                    sg_sort_order=None,
                )

    def delete(self, entity_type, entity_id):
        self._log("delete", entity_type, entity_id)
        self.retired.add((entity_type, entity_id))
        return True

    def revive(self, entity_type, entity_id):
        self._log("revive", entity_type, entity_id)
        self.retired.discard((entity_type, entity_id))
        return True

    def batch(self, requests):
        self._log("batch", requests)
        out = []
        for r in requests:
            calls = len(self.calls)
            if r["request_type"] == "create":
                out.append(self.create(r["entity_type"], r["data"], r.get("return_fields")))
            elif r["request_type"] == "update":
                out.append(self.update(r["entity_type"], r["entity_id"], r["data"], r.get("multi_entity_update_modes")))
            else:
                out.append(self.delete(r["entity_type"], r["entity_id"]))
            del self.calls[calls:]
        return out

    def upload(self, entity_type, entity_id, path, field_name=None, display_name=None, tag_list=None):
        self._log("upload", entity_type, entity_id, path, field_name=field_name, display_name=display_name)
        name = Path(path).name
        attachment = self.add(
            "Attachment",
            filename=name,
            this_file={"type": "Attachment", "name": display_name or name, "url": f"https://fake/{name}"},
            attachment_links=[{"type": entity_type, "id": entity_id}],
        )
        self.files[attachment["id"]] = Path(path).read_bytes()
        if field_name:
            self.records[entity_type][entity_id][field_name] = {
                "type": "Attachment",
                "id": attachment["id"],
                "name": display_name or name,
                "url": f"https://fake/{name}",
            }
        return attachment["id"]

    def upload_thumbnail(self, entity_type, entity_id, path, **kwargs):
        self._log("upload_thumbnail", entity_type, entity_id, path)
        attachment = self.add("Attachment", filename=Path(path).name)
        self.files[attachment["id"]] = Path(path).read_bytes()
        self.records[entity_type][entity_id]["image"] = f"https://fake/thumb/{Path(path).name}"
        return attachment["id"]

    def download_attachment(self, attachment=False, file_path=None, attachment_id=None):
        self._log("download_attachment", attachment, file_path=file_path)
        data = b"fake-bytes"
        if isinstance(attachment, dict) and attachment.get("id") in self.files:
            data = self.files[attachment["id"]]
        if file_path:
            Path(file_path).write_bytes(data)
            return file_path
        return data
