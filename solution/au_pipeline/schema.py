"""Loading workflow lead schemas and the disposition catalogue.

Nothing here is specific to a workflow: any ``*.json`` schema in the schemas
directory is picked up, and field handling is driven entirely by its
``type`` / ``required`` / ``pii`` / ``reference`` / ``aliases`` / ``default``.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import normalize_header

DEFAULT_SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "assignment-a-data" / "schemas"


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    required: bool = False
    pii: bool = False
    reference: bool = False
    values: tuple[str, ...] = ()
    default: str | None = None
    aliases: tuple[str, ...] = ()

    def header_keys(self) -> set[str]:
        return {normalize_header(self.name), *(normalize_header(a) for a in self.aliases)}


@dataclass
class WorkflowSchema:
    workflow_id: str
    fields: list[Field]

    @property
    def phone_field(self) -> Field:
        for f in self.fields:
            if f.type == "phone":
                return f
        raise ValueError(f"schema {self.workflow_id} has no phone field")

    @property
    def reference_field(self) -> Field | None:
        for f in self.fields:
            if f.reference:
                return f
        return None

    def map_headers(self, headers: list[str]) -> dict[str, int]:
        """field name -> column index. Unmatched columns are ignored; if two
        columns match the same field the first one wins."""
        out: dict[str, int] = {}
        for idx, h in enumerate(headers):
            key = normalize_header(h)
            for f in self.fields:
                if f.name not in out and key in f.header_keys():
                    out[f.name] = idx
                    break
        return out


@dataclass(frozen=True)
class Disposition:
    code: str
    is_terminal: bool
    is_success: bool


@dataclass
class Catalogue:
    schemas: dict[str, WorkflowSchema]
    dispositions: dict[str, dict[str, Disposition]] = field(default_factory=dict)


def _bool(s: str) -> bool:
    return str(s).strip().lower() in {"true", "1", "yes", "y", "t"}


def load_catalogue(schemas_dir: Path | str = DEFAULT_SCHEMAS_DIR) -> Catalogue:
    schemas_dir = Path(schemas_dir)
    schemas: dict[str, WorkflowSchema] = {}
    for p in sorted(schemas_dir.glob("*.json")):
        raw = json.loads(p.read_text(encoding="utf-8"))
        fields = [
            Field(
                name=f["name"],
                type=f["type"],
                required=bool(f.get("required", False)),
                pii=bool(f.get("pii", False)),
                reference=bool(f.get("reference", False)),
                values=tuple(f.get("values", ())),
                default=f.get("default"),
                aliases=tuple(f.get("aliases", ())),
            )
            for f in raw["fields"]
        ]
        schemas[raw["workflow_id"]] = WorkflowSchema(raw["workflow_id"], fields)

    dispositions: dict[str, dict[str, Disposition]] = {}
    disp_path = schemas_dir / "dispositions.csv"
    if disp_path.exists():
        with disp_path.open(newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                d = Disposition(row["code"].strip(), _bool(row["is_terminal"]), _bool(row["is_success"]))
                dispositions.setdefault(row["workflow_id"].strip(), {})[d.code] = d
    return Catalogue(schemas, dispositions)
