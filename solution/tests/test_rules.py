from datetime import datetime, timezone

from au_pipeline.report import Call, DispositionEvent, effective_disposition, lead_bucket
from au_pipeline.schema import Disposition

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
CAT = {
    "renewed": Disposition("renewed", True, True),
    "callback": Disposition("callback", False, False),
}


def ev(eid, kind, at, code):
    return DispositionEvent(eid, f"disposition.{kind}", at, code)


def test_no_disposition():
    assert effective_disposition([]) is None


def test_latest_set_wins():
    evs = [ev("e2", "set", "2026-10-01T10:00", "b"), ev("e1", "set", "2026-10-01T09:00", "a")]
    assert effective_disposition(evs) == "b"


def test_override_beats_later_set():
    evs = [ev("e1", "override", "2026-10-01T09:00", "o"), ev("e2", "set", "2026-10-01T10:00", "s")]
    assert effective_disposition(evs) == "o"


def test_latest_override_wins_and_ties_are_deterministic():
    evs = [ev("e1", "override", "2026-10-01T09:00", "a"), ev("e3", "override", "2026-10-01T11:00", "c"),
           ev("e2", "override", "2026-10-01T11:00", "b")]
    assert effective_disposition(evs) == "c"
    assert effective_disposition(list(reversed(evs))) == "c"


def test_unparseable_time_sorts_first():
    evs = [ev("e9", "set", None, "x"), ev("e1", "set", "2026-10-01T09:00", "y")]
    assert effective_disposition(evs) == "y"


def call(**kw):
    return Call(call_id=kw.pop("cid", "c"), initiated_at=T0, **kw)


def test_bucket_no_calls():
    assert lead_bucket([], CAT) == "yet_to_reach_out"


def test_bucket_terminal_completes():
    calls = [call(telephony_failed=True), call(connected=True, disposition="renewed")]
    assert lead_bucket(calls, CAT) == "completed"


def test_bucket_all_telephony_failed():
    assert lead_bucket([call(telephony_failed=True), call(telephony_failed=True)], CAT) \
        == "in_progress_telephony_failed"


def test_bucket_dialed_non_terminal():
    assert lead_bucket([call(telephony_failed=True), call(connected=True, disposition="callback")], CAT) \
        == "in_progress_dialed"
    assert lead_bucket([call()], CAT) == "in_progress_dialed"
