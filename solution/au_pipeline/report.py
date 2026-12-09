"""Report generation: link the ledger to leads, derive calls, write the 5 files.

Everything is recomputed from the database on each run. This keeps reports
correct no matter the order data arrived in: an event that was an orphan
yesterday is linked today once its lead exists.
"""
from __future__ import annotations

import csv
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .normalize import ist_date, to_ist_iso
from .pii import mask_last4
from .schema import Catalogue, Disposition

CALL_EVENT_TYPES = {"call.initiated", "call.telephony_failed", "call.connected", "call.ended"}
DISPOSITION_SET = "disposition.set"
DISPOSITION_OVERRIDE = "disposition.override"
KNOWN_EVENT_TYPES = CALL_EVENT_TYPES | {DISPOSITION_SET, DISPOSITION_OVERRIDE}


# --------------------------------------------------------------------------
# Pure rules (unit tested)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class DispositionEvent:
    event_id: str
    event_type: str           # disposition.set | disposition.override
    occurred_at: str | None   # sortable UTC text, None if unparseable
    code: str


def effective_disposition(events: list[DispositionEvent]) -> str | None:
    """Latest override by occurred_at, else latest set, else None.

    Ties on occurred_at are broken by event_id so the result is
    deterministic. An unparseable timestamp sorts before every real one.
    """
    def latest(kind: str) -> str | None:
        xs = [e for e in events if e.event_type == kind]
        if not xs:
            return None
        return max(xs, key=lambda e: (e.occurred_at or "", e.event_id)).code

    return latest(DISPOSITION_OVERRIDE) or latest(DISPOSITION_SET)


@dataclass
class Call:
    call_id: str
    initiated_at: datetime            # aware, UTC
    connected: bool = False
    telephony_failed: bool = False
    disposition: str | None = None    # effective code


BUCKETS = ("yet_to_reach_out", "in_progress_telephony_failed", "in_progress_dialed", "completed")


def lead_bucket(calls: list[Call], catalogue: dict[str, Disposition]) -> str:
    if not calls:
        return "yet_to_reach_out"
    if any(c.disposition and catalogue[c.disposition].is_terminal for c in calls):
        return "completed"
    if all(c.telephony_failed for c in calls):
        return "in_progress_telephony_failed"
    return "in_progress_dialed"


# --------------------------------------------------------------------------
# Linking and derivation
# --------------------------------------------------------------------------

@dataclass
class Lead:
    lead_id: int
    workflow_id: str
    external_ref: str
    batch_id: str
    phone_last4: str
    calls: list[Call] = field(default_factory=list)


@dataclass
class Derived:
    leads: list[Lead]
    orphan_events: int
    unknown_disposition_events: int


def derive(conn: sqlite3.Connection, catalogue: Catalogue) -> Derived:
    leads: dict[int, Lead] = {}
    by_identity: dict[tuple[str, str], int] = {}
    for r in conn.execute(
        "SELECT lead_id, workflow_id, phone_hash, phone_last4, batch_id, external_ref FROM leads"
    ):
        leads[r["lead_id"]] = Lead(r["lead_id"], r["workflow_id"], r["external_ref"] or "",
                                   r["batch_id"], r["phone_last4"])
        by_identity[(r["workflow_id"], r["phone_hash"])] = r["lead_id"]

    events = conn.execute(
        "SELECT event_id, event_type, workflow_id, call_id, phone_hash, occurred_at_utc,"
        " disposition_code FROM events ORDER BY file_id, line_number"
    ).fetchall()

    # Pass 1: link everything that carries a phone. Remember which lead each
    # call belongs to, so overrides (no phone) can follow their call_id.
    linked: list[tuple[int, sqlite3.Row]] = []
    pending_overrides: list[sqlite3.Row] = []
    call_lead: dict[tuple[str, str], int] = {}
    orphans = 0
    for e in events:
        lead_id = by_identity.get((e["workflow_id"], e["phone_hash"])) if e["phone_hash"] else None
        if lead_id is None:
            if e["event_type"] == DISPOSITION_OVERRIDE:
                pending_overrides.append(e)
            else:
                orphans += 1
            continue
        linked.append((lead_id, e))
        if e["call_id"] is not None:
            call_lead.setdefault((e["workflow_id"], e["call_id"]), lead_id)

    # Pass 2: overrides link through their call to that call's lead.
    for e in pending_overrides:
        lead_id = call_lead.get((e["workflow_id"], e["call_id"])) if e["call_id"] is not None else None
        if lead_id is None:
            orphans += 1
        else:
            linked.append((lead_id, e))

    # Group linked events by call.
    initiated: dict[tuple[int, str], datetime] = {}
    connected: set[tuple[int, str]] = set()
    failed: set[tuple[int, str]] = set()
    dispositions: dict[tuple[int, str], list[DispositionEvent]] = defaultdict(list)
    unknown = 0
    for lead_id, e in linked:
        etype = e["event_type"]
        if etype not in KNOWN_EVENT_TYPES or e["call_id"] is None:
            continue
        key = (lead_id, e["call_id"])
        if etype in (DISPOSITION_SET, DISPOSITION_OVERRIDE):
            code = e["disposition_code"]
            if code not in catalogue.dispositions.get(e["workflow_id"], {}):
                unknown += 1
                continue
            dispositions[key].append(DispositionEvent(e["event_id"], etype, e["occurred_at_utc"], code))
        elif etype == "call.initiated":
            if e["occurred_at_utc"] is None:
                continue
            ts = datetime.fromisoformat(e["occurred_at_utc"])
            if key not in initiated or ts < initiated[key]:
                initiated[key] = ts
        elif etype == "call.connected":
            connected.add(key)
        elif etype == "call.telephony_failed":
            failed.add(key)

    # A call exists only if its call.initiated is present and linked.
    for (lead_id, call_id), ts in initiated.items():
        key = (lead_id, call_id)
        leads[lead_id].calls.append(Call(
            call_id=call_id,
            initiated_at=ts,
            connected=key in connected,
            telephony_failed=key in failed,
            disposition=effective_disposition(dispositions.get(key, [])),
        ))
    for lead in leads.values():
        lead.calls.sort(key=lambda c: (c.initiated_at, c.call_id))

    return Derived(list(leads.values()), orphans, unknown)


# --------------------------------------------------------------------------
# Writers
# --------------------------------------------------------------------------

def _b(v: bool) -> str:
    return "true" if v else "false"


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def write_reports(conn: sqlite3.Connection, catalogue: Catalogue, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    d = derive(conn, catalogue)
    disp = catalogue.dispositions

    def is_success(wf: str, code: str | None) -> bool:
        return bool(code) and disp[wf][code].is_success

    # 1. batch_summary.csv
    summary: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: dict.fromkeys(BUCKETS, 0))
    buckets: dict[int, str] = {}
    for lead in d.leads:
        buckets[lead.lead_id] = b = lead_bucket(lead.calls, disp.get(lead.workflow_id, {}))
        summary[(lead.workflow_id, lead.batch_id)][b] += 1
    _write_csv(
        out_dir / "batch_summary.csv",
        ["workflow_id", "batch_id", "total_leads", *BUCKETS],
        [[wf, batch, sum(c.values()), *(c[b] for b in BUCKETS)]
         for (wf, batch), c in sorted(summary.items())],
    )

    # 2. daily_overview.csv
    daily: dict[tuple[str, str], dict] = defaultdict(lambda: {"total": 0, "connected": 0, "success": set()})
    for lead in d.leads:
        for c in lead.calls:
            day = daily[(lead.workflow_id, ist_date(c.initiated_at))]
            day["total"] += 1
            day["connected"] += c.connected
            if is_success(lead.workflow_id, c.disposition):
                day["success"].add(lead.lead_id)
    _write_csv(
        out_dir / "daily_overview.csv",
        ["workflow_id", "date", "total_calls", "connected_calls", "connectivity_rate", "success_leads"],
        [[wf, date, v["total"], v["connected"], f"{v['connected'] / v['total']:.4f}", len(v["success"])]
         for (wf, date), v in sorted(daily.items())],
    )

    # 3. lead_report.csv
    rows = []
    for lead in sorted(d.leads, key=lambda l: (l.workflow_id, l.external_ref, l.batch_id, l.lead_id)):
        calls = lead.calls  # sorted by initiated time
        with_disp = [c for c in calls if c.disposition]
        rows.append([
            lead.workflow_id,
            lead.external_ref,
            lead.batch_id,
            mask_last4(lead.phone_last4),
            buckets[lead.lead_id],
            len(calls),
            sum(c.connected for c in calls),
            to_ist_iso(calls[-1].initiated_at) if calls else "",
            with_disp[-1].disposition if with_disp else "",
            _b(any(is_success(lead.workflow_id, c.disposition) for c in calls)),
        ])
    _write_csv(
        out_dir / "lead_report.csv",
        ["workflow_id", "external_ref", "batch_id", "phone_masked", "bucket", "total_calls",
         "connected_calls", "last_call_at", "current_disposition", "ever_success"],
        rows,
    )

    # 4. rejections.csv
    _write_csv(
        out_dir / "rejections.csv",
        ["workflow_id", "batch_id", "row_number", "reason"],
        [list(r) for r in conn.execute(
            "SELECT workflow_id, batch_id, row_number, reason FROM lead_rows"
            " WHERE outcome='rejected' ORDER BY workflow_id, batch_id, row_number"
        )],
    )

    # 5. data_quality.json
    q = conn.execute(
        "SELECT COUNT(*) AS total,"
        " COALESCE(SUM(outcome='rejected'), 0) AS rejected,"
        " COALESCE(SUM(outcome='merged'), 0) AS merged,"
        " COALESCE(SUM(CASE WHEN outcome<>'rejected' THEN field_warnings END), 0) AS warnings"
        " FROM lead_rows"
    ).fetchone()
    e = conn.execute(
        "SELECT COALESCE(SUM(lines_total), 0) AS total, COALESCE(SUM(lines_malformed), 0) AS malformed,"
        " COALESCE(SUM(lines_duplicate), 0) AS duplicate FROM ingested_files WHERE kind='events'"
    ).fetchone()
    quality = {
        "lead_rows_total": q["total"],
        "lead_rows_rejected": q["rejected"],
        "rejections_by_reason": {r[0]: r[1] for r in conn.execute(
            "SELECT reason, COUNT(*) FROM lead_rows WHERE outcome='rejected' GROUP BY reason ORDER BY reason")},
        "duplicate_lead_rows_merged": q["merged"],
        "field_warnings": q["warnings"],
        "events_total": e["total"],
        "malformed_events": e["malformed"],
        "duplicate_events_dropped": e["duplicate"],
        "orphan_events": d.orphan_events,
        "unknown_disposition_events": d.unknown_disposition_events,
    }
    (out_dir / "data_quality.json").write_text(json.dumps(quality, indent=2) + "\n", encoding="utf-8")
    return quality
