from datetime import datetime, timezone

import pytest

from au_pipeline.normalize import (
    normalize_date, normalize_decimal, normalize_enum, normalize_header,
    normalize_phone, parse_timestamp, to_ist_iso,
)


@pytest.mark.parametrize("raw", [
    "9876543210", "+91 98765 43210", "91-98765-43210", "098765 43210",
    "(+91) 9876543210", "+919876543210",
])
def test_phone_valid_forms(raw):
    assert normalize_phone(raw) == "+919876543210"


@pytest.mark.parametrize("raw", [
    None, "", "12345", "5876543210",          # starts with 5
    "98765432101", "1919876543210", "abc",
])
def test_phone_invalid(raw):
    assert normalize_phone(raw) is None


@pytest.mark.parametrize("raw,expected", [
    ("2026-09-07", "2026-09-07"),
    ("07/09/2026", "2026-09-07"),       # day-first
    ("07-09-2026", "2026-09-07"),
    ("7-Sep-2026", "2026-09-07"),
    ("07-sep-2026", "2026-09-07"),
])
def test_date_formats(raw, expected):
    assert normalize_date(raw) == expected


@pytest.mark.parametrize("raw", ["31/02/2026", "2026-13-01", "32-Jan-2026", "07-Foo-2026", "next week", ""])
def test_date_invalid(raw):
    assert normalize_date(raw) is None


@pytest.mark.parametrize("raw,expected", [
    ("1234", "1234.00"), ("1,234.5", "1234.50"), ("₹ 12,500", "12500.00"),
    ("Rs. 99.999", "100.00"), ("rs 5", "5.00"), ("INR 0", "0.00"), ("0.005", "0.01"),
])
def test_decimal_valid(raw, expected):
    assert normalize_decimal(raw) == expected


@pytest.mark.parametrize("raw", ["-5", "₹ -5", "N/A", "abc", "1.2.3", "-"])
def test_decimal_invalid(raw):
    assert normalize_decimal(raw) is None


def test_enum_case_insensitive():
    assert normalize_enum(" HI ", ["en", "hi"]) == "hi"
    assert normalize_enum("fr", ["en", "hi"]) is None


def test_header_normalisation():
    assert normalize_header("  Mobile_No ") == "mobile no"
    assert normalize_header("Phone   Number") == "phone number"


def test_timestamp_zones():
    utc = datetime(2026, 10, 14, 12, 25, 24, tzinfo=timezone.utc)
    assert parse_timestamp("2026-10-14T12:25:24Z") == utc
    assert parse_timestamp("2026-10-14T17:55:24+05:30") == utc
    assert parse_timestamp("2026-10-14 17:55:24") == utc          # naive = IST
    assert parse_timestamp("not a time") is None
    assert parse_timestamp(None) is None
    assert to_ist_iso(utc) == "2026-10-14T17:55:24+05:30"
