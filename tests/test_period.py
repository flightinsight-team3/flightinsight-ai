"""Date ranges for the statistics tools. No network."""

from datetime import date

import pytest

from app.tools.period import Period, coverage_note, label, parse_period


@pytest.mark.parametrize(
    "start,end,expected",
    [
        ("202401", None, (date(2024, 1, 1), date(2024, 1, 31))),
        (202402, None, (date(2024, 2, 1), date(2024, 2, 29))),  # leap year
        ("2024-01", "2024-02", (date(2024, 1, 1), date(2024, 2, 29))),
        ("2024-01-05", "2024-01-10", (date(2024, 1, 5), date(2024, 1, 10))),
        ("20240105", None, (date(2024, 1, 5), date(2024, 1, 5))),
        ("2024-1-5", "202401", (date(2024, 1, 5), date(2024, 1, 31))),
        (date(2024, 1, 5), date(2024, 2, 3), (date(2024, 1, 5), date(2024, 2, 3))),
    ],
)
def test_parse_period(start, end, expected):
    period = parse_period(start, end)
    assert (period.start, period.end) == expected


@pytest.mark.parametrize(
    "start,end,message",
    [("January", None, "start must be"), ("2024-13", None, "start must be"),
     ("2024-02-30", None, "start must be"), ("202401", "x", "end must be"),
     ("2024-01-10", "2024-01-05", "after")],
)  # fmt: skip
def test_bad_periods_raise(start, end, message):
    with pytest.raises(ValueError, match=message):
        parse_period(start, end)


def test_whole_months_and_keys():
    assert parse_period("202401", "202402").whole_months
    assert not parse_period("2024-01-01", "2024-01-30").whole_months
    period = parse_period("2024-01-05", "2024-02-03")
    assert (period.start_key, period.end_key) == (20240105, 20240203)
    assert (period.start_month, period.end_month) == (202401, 202402)


@pytest.mark.parametrize(
    "start,end,text",
    [
        (date(2024, 1, 1), date(2024, 1, 31), "January 2024"),
        (date(2024, 1, 1), date(2024, 2, 29), "January–February 2024"),
        (date(2024, 1, 5), date(2024, 1, 5), "January 5, 2024"),
        (date(2024, 1, 5), date(2024, 1, 10), "January 5–10, 2024"),
        (date(2024, 1, 20), date(2024, 2, 3), "January 20 – February 3, 2024"),
        (date(2023, 12, 30), date(2024, 1, 2), "December 30, 2023 – January 2, 2024"),
    ],
)
def test_label(start, end, text):
    assert label(start, end) == text


def test_coverage_note_only_when_data_is_short():
    asked = Period(date(2024, 2, 20), date(2024, 3, 10))
    note = coverage_note(asked, 20240101, 20240229)
    assert note.startswith("the loaded data only covers February 20–29, 2024")
    assert coverage_note(Period(date(2024, 1, 5), date(2024, 1, 10)), 20240105, 20240110) is None
    assert coverage_note(asked, None, None) is None
