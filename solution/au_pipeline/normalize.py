"""Pure value-normalisation rules from the spec. No I/O, no database.

Every function returns the normalised value, or ``None`` when the input is
present but invalid. Callers decide what "invalid" means for the row
(rejection vs. field warning).
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

IST = timezone(timedelta(hours=5, minutes=30))

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def normalize_header(h: str) -> str:
    """lower-case, trim, collapse every run of '_' / whitespace into one space."""
    return re.sub(r"[\s_]+", " ", (h or "").strip().lower()).strip()


def clean(value) -> str | None:
    """Trim a raw cell; empty means missing (None)."""
    if value is None:
        return None
    v = str(value).strip()
    return v or None


def normalize_phone(raw: str | None) -> str | None:
    """Indian mobile -> '+91XXXXXXXXXX', or None if invalid."""
    if raw is None:
        return None
    digits = re.sub(r"\D", "", str(raw))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    return None


_DATE_PATTERNS = [
    # (regex, group order) -> year, month, day
    (re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})"), ("y", "m", "d")),
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"), ("d", "m", "y")),
    (re.compile(r"(\d{1,2})-(\d{1,2})-(\d{4})"), ("d", "m", "y")),
    (re.compile(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})"), ("d", "mon", "y")),
]


def normalize_date(raw: str | None) -> str | None:
    """Accepted formats -> ISO 'YYYY-MM-DD'. Day-first. Impossible dates -> None."""
    if raw is None:
        return None
    s = raw.strip()
    for rx, order in _DATE_PATTERNS:
        m = rx.fullmatch(s)
        if not m:
            continue
        parts = dict(zip(order, m.groups()))
        if "mon" in parts:
            month = _MONTHS.get(parts["mon"].lower())
            if month is None:
                return None
        else:
            month = int(parts["m"])
        try:
            return date(int(parts["y"]), month, int(parts["d"])).isoformat()
        except ValueError:
            return None
    return None


_CURRENCY_PREFIX = re.compile(r"(?:₹|rs\.?|inr)\s*", re.IGNORECASE)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+")


def normalize_decimal(raw: str | None) -> str | None:
    """Optional ₹/Rs/Rs./INR prefix, ',' thousands separators, >= 0, 2 dp."""
    if raw is None:
        return None
    s = raw.strip()
    m = _CURRENCY_PREFIX.match(s)
    if m:
        s = s[m.end():]
    if not _NUMBER.fullmatch(s):
        return None  # also rejects negatives, words, '-', 'N/A'
    try:
        d = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    if d < 0:
        return None
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def normalize_enum(raw: str | None, values: list[str]) -> str | None:
    if raw is None:
        return None
    v = raw.strip().lower()
    allowed = {str(x).lower() for x in values}
    return v if v in allowed else None


def parse_timestamp(raw) -> datetime | None:
    """'...Z', '...+05:30' or naive (= IST) -> aware UTC datetime. None if unparseable."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def to_ist_iso(dt_utc: datetime) -> str:
    return dt_utc.astimezone(IST).isoformat(timespec="seconds")


def ist_date(dt_utc: datetime) -> str:
    return dt_utc.astimezone(IST).date().isoformat()
