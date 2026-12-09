"""SQLite storage. See SUBMISSION.md for the reasoning behind each table."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .pii import key_fingerprint

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per source file ingested. file_id gives the global ingest order
-- (drop order, then file-name order). The UNIQUE key makes re-ingest a no-op.
CREATE TABLE IF NOT EXISTS ingested_files (
    file_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('leads', 'events')),
    workflow_id     TEXT NOT NULL DEFAULT '',          -- '' for event files
    file_name       TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    source_path     TEXT NOT NULL,
    ingested_at     TEXT NOT NULL,
    lines_total     INTEGER,                           -- event files only
    lines_malformed INTEGER,
    lines_duplicate INTEGER,
    UNIQUE (kind, workflow_id, file_name, sha256)
);

-- The current state of each lead: one row per (workflow_id, phone).
-- No PII: the phone is a keyed hash plus its last 4 digits, and the name is
-- never stored. attributes holds the merged non-PII fields as JSON.
CREATE TABLE IF NOT EXISTS leads (
    lead_id         INTEGER PRIMARY KEY,
    workflow_id     TEXT NOT NULL,
    phone_hash      TEXT NOT NULL,
    phone_last4     TEXT NOT NULL CHECK (length(phone_last4) = 4),
    batch_id        TEXT NOT NULL,                     -- first batch, never changes
    external_ref    TEXT,                              -- value of the schema's reference field
    raw_attributes  TEXT NOT NULL,                     -- merged non-PII values, nulls kept (merge input)
    attributes      TEXT NOT NULL,                     -- raw_attributes with schema defaults applied
    created_file_id INTEGER NOT NULL REFERENCES ingested_files(file_id),
    updated_file_id INTEGER NOT NULL REFERENCES ingested_files(file_id),
    UNIQUE (workflow_id, phone_hash)
);

-- What happened to every non-blank lead row: the audit trail behind
-- rejections.csv and the lead counts in data_quality.json. No PII.
CREATE TABLE IF NOT EXISTS lead_rows (
    file_id        INTEGER NOT NULL REFERENCES ingested_files(file_id),
    row_number     INTEGER NOT NULL,
    workflow_id    TEXT NOT NULL,
    batch_id       TEXT NOT NULL,
    outcome        TEXT NOT NULL CHECK (outcome IN ('created', 'merged', 'rejected')),
    reason         TEXT,
    field_warnings INTEGER NOT NULL DEFAULT 0,
    lead_id        INTEGER REFERENCES leads(lead_id),
    PRIMARY KEY (file_id, row_number),
    CHECK ((outcome = 'rejected') = (reason IS NOT NULL))
);

-- The interaction ledger: append-only, one row per distinct event_id.
-- Events are NOT linked to leads here. Linking happens at report time, so an
-- event that arrives before its lead is picked up automatically.
CREATE TABLE IF NOT EXISTS events (
    event_id         TEXT PRIMARY KEY,
    file_id          INTEGER NOT NULL REFERENCES ingested_files(file_id),
    line_number      INTEGER NOT NULL,
    event_type       TEXT,
    workflow_id      TEXT,
    call_id          TEXT,
    phone_hash       TEXT,                             -- NULL: missing or invalid phone
    occurred_at_utc  TEXT,                             -- NULL: unparseable timestamp
    disposition_code TEXT,
    payload          TEXT
);
CREATE INDEX IF NOT EXISTS events_call ON events (workflow_id, call_id);

CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events ledger is append-only'); END;
"""


def connect(db_path: str | Path, key: bytes) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), isolation_level=None)  # explicit transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    # Safe with WAL: a crash can lose only the last commit, and an unfinished
    # file is not registered, so re-running ingest picks it up again.
    conn.execute("PRAGMA synchronous = NORMAL")
    # The event_id and (workflow_id, phone_hash) indexes get random inserts;
    # the default 2 MB page cache thrashes on large drops. 256 MB is a ceiling,
    # not an allocation.
    conn.execute("PRAGMA cache_size = -262144")
    conn.execute("PRAGMA mmap_size = 1073741824")
    conn.executescript(SCHEMA_SQL)
    _check_key(conn, key)
    return conn


def _check_key(conn: sqlite3.Connection, key: bytes) -> None:
    fp = key_fingerprint(key)
    row = conn.execute("SELECT value FROM meta WHERE key = 'pii_key_fingerprint'").fetchone()
    if row is None:
        conn.execute("INSERT INTO meta (key, value) VALUES ('pii_key_fingerprint', ?)", (fp,))
    elif row["value"] != fp:
        raise SystemExit(
            "error: AU_PII_KEY differs from the key this database was built with; "
            "phone hashes would not match. Use the original key or a new database."
        )
