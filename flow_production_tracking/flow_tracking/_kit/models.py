"""The field-descriptor model: how a tracker library describes its schema to the kit.

A library reads its tracker's schema into these models. Everything the kit's dynamic nodes do comes from them.
`native_type` keeps the tracker's own word; `kind` is the kit's word and only picks the node input.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FieldKind(StrEnum):
    """How the kit shows a field."""

    TEXT = "text"  # text box
    NUMBER = "number"  # integer input
    FLOAT = "float"  # number input
    BOOL = "bool"  # toggle
    DATE = "date"  # text box, ISO date
    DATETIME = "datetime"  # text box, ISO date-time
    CHOICE = "choice"  # dropdown, typed values allowed
    MULTICHOICE = "multichoice"  # multi-select
    LINK = "link"  # entity pin
    MULTILINK = "multilink"  # entity list pin, with add / remove / set
    FILE = "file"  # file input
    JSON = "json"  # JSON input
    READONLY = "readonly"  # output only (Find)
    ANY = "any"  # not loaded yet: typed text stays text, wired values pass through, the tracker checks them


#: Kinds that hold a list of things, so a list wired into them is not a fan-out.
LIST_KINDS = frozenset({FieldKind.MULTICHOICE, FieldKind.MULTILINK, FieldKind.JSON, FieldKind.FILE})


class Choice(BaseModel):
    """One value of a list or status field: the stored value and what the tracker's UI calls it."""

    model_config = ConfigDict(frozen=True)

    value: str
    label: str = ""


class Ref(BaseModel):
    """A pointer to one tracker record. `id` is the tracker's id (int for ShotGrid, str for ftrack)."""

    model_config = ConfigDict(frozen=True)

    type: str
    id: int | str
    name: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type, "id": self.id}
        if self.name:
            out["name"] = self.name
        return out


class FieldSpec(BaseModel):
    """One field of an entity type, in the tracker's own words plus the kit's `kind`."""

    code: str  # the tracker's own name: "sg_sequence", "custom_attributes.fstart"
    label: str = ""  # what the tracker's UI calls it: "Sequence"
    native_type: str = ""  # the tracker's data type: "entity", "status_list", "multi_entity"
    kind: FieldKind = FieldKind.TEXT
    choices: list[Choice] = Field(default_factory=list)
    link_types: list[str] = Field(default_factory=list)
    required: bool = False
    editable: bool = True  # read-only fields are offered in Find, never in Create or Update
    default: Any = None
    group: str = ""  # optional grouping, e.g. ftrack custom attributes

    @property
    def writable(self) -> bool:
        return self.editable and self.kind is not FieldKind.READONLY

    def choice_values(self) -> list[str]:
        return [c.value for c in self.choices]


class EntityTypeSpec(BaseModel):
    code: str  # "Shot", "CustomEntity01", "AssetBuild"
    label: str = ""  # "Shot", "Set", "Asset Build"
    fields: dict[str, FieldSpec] = Field(default_factory=dict)
    name_field: str = "name"  # the field that names a record: "code", "name", "content"

    def required_codes(self) -> list[str]:
        return [code for code, f in self.fields.items() if f.required and f.writable]

    def writable_codes(self) -> list[str]:
        return [code for code, f in self.fields.items() if f.writable]


class SchemaSnapshot(BaseModel):
    site: str
    project: Ref | None = None
    types: dict[str, EntityTypeSpec] = Field(default_factory=dict)
    loaded_at: datetime | None = None


class ParamSpec(BaseModel):
    """One node parameter a declaration asks for. `declare(snapshot, settings) -> list[ParamSpec]`.

    The kit keeps a parameter across a rebuild when `name` and `signature()` match; everything else
    (label, tooltip, choices, default, required) is refreshed in place.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    kind: FieldKind
    label: str = ""
    tooltip: str = ""
    required: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()
    link_types: tuple[str, ...] = ()
    group: str = ""  # ParameterGroup the parameter sits in, e.g. "values"
    field: str = ""  # the tracker field code this parameter writes or reads, if any
    output: bool = False  # an output-only parameter (Find results); inputs otherwise

    def signature(self) -> tuple[Any, ...]:
        """What must match for a parameter to survive a rebuild."""
        return (self.kind, self.output)
