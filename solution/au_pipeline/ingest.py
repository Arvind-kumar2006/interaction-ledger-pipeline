"""Ingest of lead CSVs and event JSONL files into the database.

Ingest only records facts. Leads are validated, normalised and merged here,
because merge order is defined by ingest order. Events are deduplicated and
appended to the ledger. Linking events to leads, and every count that
depends on linking, happens in report.py. See SUBMISSION.md for why.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import pii
from .normalize import (
    clean,
    normalize_date,
    normalize_decimal,
    normalize_enum,
    normalize_phone,
    parse_timestamp,
)
from .schema import Catalogue, Field, WorkflowSchema

UTC_FMT = "%Y-%m-%dT%H:%M:%S.%f+00:00"  # fixed width, so it sorts as text


# --------------------------------------------------------------------------
# Drop discovery
# --------------------------------------------------------------------------

def _natural_key(p: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def is_drop(path: Path) -> bool:
    return (path / "leads").is_dir() or (path / "events").is_dir()


def expand_drops(paths: list[Path]) -> list[Path]:
    """Each argument is a drop, or a folder of drops (processed in natural
    name order, so drop_2 comes before drop_10)."""
    out: list[Path] = []
    for p in paths:
        if not p.is_dir():
            raise SystemExit(f"error: {p} is not a directory")
        if is_drop(p):
            out.append(p)
            continue
        subs = sorted((d for d in p.iterdir() if d.is_dir() and is_drop(d)), key=_natural_key)
        if not subs:
            raise SystemExit(f"error: {p} has no leads/ or events/ folder and contains no drops")
        out.extend(subs)
    return out


# --------------------------------------------------------------------------
# File bookkeeping
# --------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _already_ingested(conn, kind: str, workflow_id: str, path: Path, sha: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM ingested_files WHERE kind=? AND workflow_id=? AND file_name=? AND sha256=?",
        (kind, workflow_id, path.name, sha),
    ).fetchone() is not None


def _register_file(conn, kind: str, workflow_id: str, path: Path, sha: str) -> int:
    cur = conn.execute(
        "INSERT INTO ingested_files (kind, workflow_id, file_name, sha256, source_path, ingested_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (kind, workflow_id, path.name, sha, str(path.resolve()),
         datetime.now(timezone.utc).isoformat(timespec="seconds")),
    )
    return cur.lastrowid


# --------------------------------------------------------------------------
# Leads
# --------------------------------------------------------------------------

@dataclass
class RowResult:
    reason: str | None = None              # set -> rejected
    values: dict[str, str | None] = field(default_factory=dict)
    warnings: int = 0
    phone: str | None = None               # canonical identity phone


def _normalize_value(f: Field, raw: str) -> str | None:
    if f.type == "string":
        return raw
    if f.type == "phone":
        return normalize_phone(raw)
    if f.type == "date":
        return normalize_date(raw)
    if f.type == "decimal":
        return normalize_decimal(raw)
    if f.type == "enum":
        return normalize_enum(raw, list(f.values))
    raise ValueError(f"unsupported field type {f.type!r} for field {f.name!r}")


def validate_row(schema: WorkflowSchema, cells: dict[str, str | None]) -> RowResult:
    """Apply the spec's row rules. ``cells`` maps field name -> raw cell.

    Fields are walked in schema order and the first failure is the reason.
    Required + missing -> missing_required:<f>; phone present but invalid ->
    invalid_phone; any other required field present but invalid ->
    invalid:<f> (our call, see SUBMISSION.md). Optional + invalid -> null and
    one field warning.
    """
    res = RowResult()
    identity_field = schema.phone_field.name
    for f in schema.fields:
        raw = clean(cells.get(f.name))
        if raw is None:
            if f.required:
                return RowResult(reason=f"missing_required:{f.name}")
            res.values[f.name] = None
            continue
        value = _normalize_value(f, raw)
        if value is None:
            if f.type == "phone":
                return RowResult(reason="invalid_phone")
            if f.required:
                return RowResult(reason=f"invalid:{f.name}")
            res.warnings += 1
        res.values[f.name] = value
    res.phone = res.values.get(identity_field)
    if res.phone is None:  # optional identity phone that is absent: no identity
        return RowResult(reason=f"missing_required:{identity_field}")
    return res


def _apply_defaults(schema: WorkflowSchema, merged: dict) -> dict:
    return {f.name: (merged.get(f.name) if merged.get(f.name) is not None else f.default)
            for f in schema.fields if not f.pii}


def ingest_lead_file(conn: sqlite3.Connection, schema: WorkflowSchema, path: Path, key: bytes) -> str:
    sha = _sha256(path)
    wf = schema.workflow_id
    if _already_ingested(conn, "leads", wf, path, sha):
        return f"skip   {wf}/{path.name} (already ingested)"

    batch_id = path.stem
    ref_name = schema.reference_field.name if schema.reference_field else None
    non_pii = [f.name for f in schema.fields if not f.pii]
    counts = {"created": 0, "merged": 0, "rejected": 0}

    conn.execute("BEGIN IMMEDIATE")
    try:
        file_id = _register_file(conn, "leads", wf, path, sha)
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh)
            header = next(reader, None) or []
            colmap = schema.map_headers(header)
            row_number = 0
            for row in reader:
                if all(not c.strip() for c in row):
                    continue  # blank rows are skipped and not counted
                row_number += 1
                cells = {name: (row[i] if i < len(row) else None) for name, i in colmap.items()}
                res = validate_row(schema, cells)

                if res.reason:
                    conn.execute(
                        "INSERT INTO lead_rows (file_id, row_number, workflow_id, batch_id, outcome, reason)"
                        " VALUES (?, ?, ?, ?, 'rejected', ?)",
                        (file_id, row_number, wf, batch_id, res.reason),
                    )
                    counts["rejected"] += 1
                    continue

                h = pii.phone_hash(res.phone, key)
                incoming = {n: res.values.get(n) for n in non_pii}  # PII values dropped here
                existing = conn.execute(
                    "SELECT lead_id, raw_attributes FROM leads WHERE workflow_id=? AND phone_hash=?",
                    (wf, h),
                ).fetchone()
                if existing is None:
                    merged = incoming
                    cur = conn.execute(
                        "INSERT INTO leads (workflow_id, phone_hash, phone_last4, batch_id, external_ref,"
                        " raw_attributes, attributes, created_file_id, updated_file_id)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (wf, h, res.phone[-4:], batch_id, (merged.get(ref_name) if ref_name else None),
                         json.dumps(merged, sort_keys=True),
                         json.dumps(_apply_defaults(schema, merged), sort_keys=True),
                         file_id, file_id),
                    )
                    lead_id, outcome = cur.lastrowid, "created"
                else:
                    merged = json.loads(existing["raw_attributes"])
                    merged.update({k: v for k, v in incoming.items() if v is not None})
                    lead_id, outcome = existing["lead_id"], "merged"
                    conn.execute(
                        "UPDATE leads SET external_ref=?, raw_attributes=?, attributes=?, updated_file_id=?"
                        " WHERE lead_id=?",
                        ((merged.get(ref_name) if ref_name else None), json.dumps(merged, sort_keys=True),
                         json.dumps(_apply_defaults(schema, merged), sort_keys=True),
                         file_id, lead_id),
                    )
                conn.execute(
                    "INSERT INTO lead_rows (file_id, row_number, workflow_id, batch_id, outcome,"
                    " field_warnings, lead_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (file_id, row_number, wf, batch_id, outcome, res.warnings, lead_id),
                )
                counts[outcome] += 1
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return (f"leads  {wf}/{path.name}: {counts['created']} new, {counts['merged']} merged, "
            f"{counts['rejected']} rejected")


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------

def _event_row(obj: dict, file_id: int, line_no: int, key: bytes) -> tuple:
    def s(v):
        return None if v is None else str(v)

    phone = normalize_phone(s(obj.get("phone")))
    ts = parse_timestamp(obj.get("occurred_at"))
    payload = obj.get("payload")
    code = payload.get("disposition_code") if isinstance(payload, dict) else None
    return (
        str(obj["event_id"]), file_id, line_no,
        s(obj.get("event_type")), s(obj.get("workflow_id")), s(obj.get("call_id")),
        pii.phone_hash(phone, key) if phone else None,  # raw phone is never stored
        ts.strftime(UTC_FMT) if ts else None,
        s(code),
        json.dumps(payload, sort_keys=True) if payload is not None else None,
    )


def ingest_event_file(conn: sqlite3.Connection, path: Path, key: bytes) -> str:
    sha = _sha256(path)
    if _already_ingested(conn, "events", "", path, sha):
        return f"skip   events/{path.name} (already ingested)"

    total = malformed = 0
    rows: list[tuple] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        file_id = _register_file(conn, "events", "", path, sha)
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line_no, line in enumerate(fh, start=1):
                if not line.strip():
                    continue  # empty lines are not "read lines"
                total += 1
                try:
                    obj = json.loads(line)
                except ValueError:
                    malformed += 1
                    continue
                if not isinstance(obj, dict) or obj.get("event_id") in (None, ""):
                    malformed += 1
                    continue
                rows.append(_event_row(obj, file_id, line_no, key))

        before = conn.total_changes
        # event_id is the primary key: a repeat (same file, earlier file or
        # earlier drop) is ignored, so the first occurrence wins.
        conn.executemany("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        inserted = conn.total_changes - before
        duplicate = len(rows) - inserted
        conn.execute(
            "UPDATE ingested_files SET lines_total=?, lines_malformed=?, lines_duplicate=? WHERE file_id=?",
            (total, malformed, duplicate, file_id),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return (f"events {path.name}: {total} lines, {inserted} new, {duplicate} duplicate, "
            f"{malformed} malformed")


# --------------------------------------------------------------------------
# Drop
# --------------------------------------------------------------------------

def ingest_drop(conn: sqlite3.Connection, catalogue: Catalogue, drop: Path, key: bytes, log=print) -> None:
    log(f"== {drop}")
    leads_dir = drop / "leads"
    if leads_dir.is_dir():
        for wf_dir in sorted((d for d in leads_dir.iterdir() if d.is_dir()), key=lambda d: d.name):
            schema = catalogue.schemas.get(wf_dir.name)
            if schema is None:
                print(f"warning: no schema for workflow {wf_dir.name!r}, skipping {wf_dir}", file=sys.stderr)
                continue
            for f in sorted(wf_dir.glob("*.csv"), key=lambda p: p.name):
                log(ingest_lead_file(conn, schema, f, key))
    events_dir = drop / "events"
    if events_dir.is_dir():
        for f in sorted(events_dir.glob("*.jsonl"), key=lambda p: p.name):
            log(ingest_event_file(conn, f, key))
