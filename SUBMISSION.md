# Submission

## Candidate
- **Name:** Arvind kumar
- **Assignment chosen:** A (Data)
- **Time spent (honest estimate):** 4 hours

## How to run
```bash
# at the repo root
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python assignment-a-data/tools/generate_data.py --seed 42 --out data

cd solution
export AU_PII_KEY='any-long-secret'        # key used to hash phone numbers
../.venv/bin/python -m au_pipeline --db ledger.db ingest ../data/drop_1
../.venv/bin/python -m au_pipeline --db ledger.db ingest ../data/drop_2
../.venv/bin/python -m au_pipeline --db ledger.db report --out reports/

../.venv/bin/python -m pytest -q tests     # 57 tests
```
Only the Python standard library and SQLite are used (pytest is needed only for the tests).
More detail is in `solution/README.md`.

## Design

There are two commands:
- **`ingest`** reads the files and saves them to the database.
- **`report`** reads the database and writes the 5 report files.

```
leads CSV   → clean + validate + merge duplicates → leads table
events JSONL → parse + drop duplicates             → events table (append-only)
                                                        ↓
report: link events to leads → build calls → pick disposition → bucket → 5 files
```

**Tables (SQLite):**
- `ingested_files`: every file already loaded, with its sha256. This makes re-runs safe.
- `leads`: one row per person, identified by `(workflow_id, phone_hash)`.
- `lead_rows`: every CSV row, marked as created, merged or rejected (with the reason).
- `events`: the ledger. `event_id` is the primary key, and triggers block UPDATE and DELETE.

**Privacy:**
- The name is never stored.
- The phone is stored only as `HMAC-SHA256(secret key, phone)`, plus its last 4 digits for
  the report.
- I used HMAC and not a plain hash because there are few enough phone numbers to guess them
  all. Without the key, the hashes can't be reversed.
- If the database is opened with a different key, the program stops with an error instead of
  giving wrong results.

**Why events are linked to leads at report time, not at ingest:**
An event can arrive before its lead. If we link at report time, the late lead is picked up
automatically, the ledger never needs editing, and "drop_1 then drop_2" gives the same result
as loading both at once.

**Safe re-runs:** each file is loaded in one transaction. If it crashes halfway, nothing is
saved, and the next run loads the file again. A file already loaded is skipped.

## Decisions & assumptions

| Decision | Why |
|---|---|
| Keep only the phone hash and last 4 digits, never the name | The reports don't need more, and less stored data is safer |
| A bad required field rejects the row; a bad optional field becomes empty with a warning | This follows the spec; the row is kept when possible |
| If a row has several problems, the first one in schema order is the reason | One clear, repeatable reason per row |
| On a duplicate lead, newer non-empty values win, but `batch_id` stays the first batch | Keeps the newest data and where the lead first came from |
| Duplicate events (same `event_id`): the first one is kept | Simple, and makes re-runs safe |
| A JSON line that is broken or has no `event_id` is "malformed" | It can't be stored or deduplicated |
| A call needs a `call.initiated` event with a valid time; if there are several, the earliest wins | The daily report needs a date for each call |
| An override with no phone is linked through its `call_id` | That's how the spec describes overrides |
| Final disposition = latest override, else latest set; ties go to the larger `event_id` | Always gives the same answer |
| Orphans are counted at report time | So they stop counting once their lead arrives |
| Python standard library + SQLite only | Few dependencies, easy to run, fast enough |

## Failure modes considered
- **Running twice:** already-loaded files are skipped and nothing changes (tested).
- **Crash mid-file:** the transaction rolls back and the next run loads the file again.
- **Dirty data:** blank rows, renamed or reordered columns, extra columns, odd phone and date
  formats, and broken JSON lines are all handled without crashing.
- **Events out of order or before their lead:** handled, because linking happens at report
  time.
- **Duplicate events, even across drops:** handled by the `event_id` primary key.
- **Wrong secret key:** refused with a clear error.
- **Not handled:** changing the secret key on an existing database, deleting data that has
  already been loaded, or schema changes after loading.

## Testing
- **Unit tests:** phone, date, money and header cleaning; disposition rules; all 4 buckets.
- **End-to-end tests** with the provided data generator:
  - re-running changes nothing;
  - drop by drop gives the same reports as all at once;
  - a wrong key is refused;
  - no real phone number or name appears in the database or the reports.
- **Extra check:** I compared the reports against a separate, quick re-implementation of the
  spec on seeds 7, 42, 1234 and 99991, and on the large dataset. They matched exactly.
- **Not tested:** killing the process mid-file, and hand-made broken CSVs beyond what the
  generator makes.

## Results
- **Large dataset** (~140k leads, ~600k events) on an Apple M2 with 8 GB of RAM: **about 59
  seconds** in total. It was ~2.5 min before I increased SQLite's cache.
- **Seed 42, small dataset:**
  - 2,057 lead rows: 108 rejected, 57 merged, 122 warnings;
  - 8,745 events: 8 malformed, 237 duplicates, 462 orphans, 18 unknown dispositions.
- **Interesting:** after drop_1 alone there are 1,123 orphans; after drop_2 only 462. Most
  "orphans" were just waiting for their lead to arrive.

**At 100k leads per day in production:** run ingest on a schedule, retry safely on failure,
alert if the rejection or orphan rate jumps, move to Postgres, and keep the secret key in a
secrets manager.

## If I had another day
1. Save event-to-lead links as they arrive, so reports don't re-scan everything.
2. Write the reports to a temp folder first, so a crash never leaves half-written reports.
3. A test that kills the process mid-ingest and checks recovery.
4. More edge-case tests for phone and date parsing.
