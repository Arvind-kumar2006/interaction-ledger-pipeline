"""End-to-end: generate a fresh dataset with the provided generator, run the CLI."""
import csv
import filecmp
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from au_pipeline.cli import main
from au_pipeline.normalize import normalize_phone

REPO = Path(__file__).resolve().parents[2]
GENERATOR = REPO / "assignment-a-data" / "tools" / "generate_data.py"
REPORTS = ["lead_report.csv", "batch_summary.csv", "daily_overview.csv", "rejections.csv", "data_quality.json"]


@pytest.fixture(scope="module", params=[3, 2026])
def data(request, tmp_path_factory):
    out = tmp_path_factory.mktemp(f"data{request.param}")
    subprocess.run([sys.executable, str(GENERATOR), "--seed", str(request.param),
                    "--scale", "small", "--out", str(out)], check=True, capture_output=True)
    return out


@pytest.fixture(autouse=True)
def pii_key(monkeypatch):
    monkeypatch.setenv("AU_PII_KEY", "test-key")


def run(db, *args):
    assert main(["--db", str(db), *args]) == 0


def assert_same_reports(a: Path, b: Path):
    for name in REPORTS:
        assert filecmp.cmp(a / name, b / name, shallow=False), name


def test_reingest_is_noop(data, tmp_path):
    db = tmp_path / "a.db"
    run(db, "ingest", str(data / "drop_1"))
    run(db, "ingest", str(data / "drop_2"))
    run(db, "report", "--out", str(tmp_path / "r1"))
    run(db, "ingest", str(data / "drop_1"), str(data / "drop_2"))   # again
    run(db, "report", "--out", str(tmp_path / "r2"))
    assert_same_reports(tmp_path / "r1", tmp_path / "r2")


def test_incremental_equals_all_at_once(data, tmp_path):
    run(tmp_path / "inc.db", "ingest", str(data / "drop_1"))
    run(tmp_path / "inc.db", "ingest", str(data / "drop_2"))
    run(tmp_path / "inc.db", "report", "--out", str(tmp_path / "inc"))
    run(tmp_path / "all.db", "ingest", str(data))                  # parent dir: every drop
    run(tmp_path / "all.db", "report", "--out", str(tmp_path / "all"))
    assert_same_reports(tmp_path / "inc", tmp_path / "all")


def test_wrong_key_is_refused(data, tmp_path, monkeypatch):
    db = tmp_path / "k.db"
    run(db, "ingest", str(data / "drop_1"))
    monkeypatch.setenv("AU_PII_KEY", "another-key")
    with pytest.raises(SystemExit, match="AU_PII_KEY"):
        main(["--db", str(db), "ingest", str(data / "drop_2")])


def test_no_plaintext_pii_in_db_or_reports(data, tmp_path):
    db = tmp_path / "p.db"
    run(db, "ingest", str(data))
    run(db, "report", "--out", str(tmp_path / "r"))

    phones, names = set(), set()
    for f in data.glob("drop_*/leads/*/*.csv"):
        with f.open(newline="", encoding="utf-8") as fh:
            for row in csv.reader(fh):
                for cell in row:
                    p = normalize_phone(cell)
                    if p:
                        phones.add(p[3:])                         # the 10 national digits
                    elif re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", cell.strip()):
                        names.add(cell.strip())
    assert phones and names

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    blobs = [p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()]
    for blob in blobs:
        text = blob.decode("utf-8", errors="ignore")
        assert not [p for p in phones if p in text], "phone digits stored in plain text"
        assert not [n for n in names if n in text], "customer name stored"
