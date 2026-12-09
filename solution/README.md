# au_pipeline: Interaction Ledger & Reporting Pipeline (Assignment A)

Python 3.11+ (developed on 3.15), standard library only. Storage is a single SQLite file.
Tests need `pytest` (see the repo root `requirements.txt`).

## Usage

Run from this `solution/` directory:

```bash
export AU_PII_KEY='some-long-random-secret'   # key for the phone HMAC; keep it out of git

python -m au_pipeline --db ledger.db ingest ../data/drop_1
python -m au_pipeline --db ledger.db ingest ../data/drop_2      # or: ingest ../data  (all drops, in order)
python -m au_pipeline --db ledger.db report --out reports/
```

- `--db` defaults to `$AU_DB`, or `au_ledger.db` if that is unset.
- `--schemas` defaults to `../assignment-a-data/schemas`.
- `ingest` takes one or more drops, or folders that contain drops (processed in natural order).
  Re-running it on files it has already seen does nothing.
- `report` writes `batch_summary.csv`, `daily_overview.csv`, `lead_report.csv`,
  `rejections.csv` and `data_quality.json` to `--out`, and prints the data-quality summary.
- If `AU_PII_KEY` is not set, a development key is used and a warning is printed. A database
  remembers a fingerprint of its key and refuses to open with a different key.

## Tests

```bash
../.venv/bin/python -m pytest -q tests     # or: python -m pytest -q tests
```

## Layout

| Module | Role |
|---|---|
| `normalize.py` | Phone, date, decimal, enum and timestamp parsing (pure functions) |
| `pii.py` | HMAC-SHA256 phone hashing, key loading and key fingerprint |
| `schema.py` | Loads workflow schemas, header aliases and the disposition catalogue |
| `db.py` | SQLite schema (append-only `events` ledger enforced by triggers), connection setup |
| `ingest.py` | File discovery, file-level idempotency, lead validation, merge and rejection, event dedupe |
| `report.py` | Report-time linking, effective disposition, buckets, the five report writers |
| `cli.py` | `ingest` / `report` commands |

See `../SUBMISSION.md` for the design, the decisions and the trade-offs.
