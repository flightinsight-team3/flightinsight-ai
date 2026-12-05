"""Date ranges for the statistics tools: a whole month ("202401"), several months, or any days
("2024-01-05" to "2024-01-10"). Dates are local departure dates, as in BTS.

Whole months are answered from the monthly Cosmos route_summaries documents; any other range
from the flight rows in Azure SQL (app.tools.flight_stats), so a question about January 5-10
never gets January's monthly numbers.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime

DATE = re.compile(r"(\d{4})-?(\d{1,2})-?(\d{1,2})")
MONTH = re.compile(r"(\d{4})-?(\d{1,2})")


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    @property
    def start_key(self) -> int:
        return date_key(self.start)

    @property
    def end_key(self) -> int:
        return date_key(self.end)

    @property
    def start_month(self) -> int:
        return self.start.year * 100 + self.start.month

    @property
    def end_month(self) -> int:
        return self.end.year * 100 + self.end.month

    @property
    def whole_months(self) -> bool:
        """Starts on the 1st and ends on the last day of a month: monthly data answers it."""
        return self.start.day == 1 and self.end.day == _last_day(self.end.year, self.end.month)

    @property
    def label(self) -> str:
        return label(self.start, self.end)


def parse_period(start, end=None, *, name: str = "start") -> Period:
    """start/end: a date (2024-01-05, 20240105) or a month (202401, 2024-01). A month as start
    means its first day, as end its last day. Without end: the same day, or the whole month."""
    first, start_is_month = _parse(start, name, end_of_month=False)
    if end in (None, ""):
        last = _month_end(first) if start_is_month else first
    else:
        last, _ = _parse(end, "end", end_of_month=True)
    if first > last:
        raise ValueError(f"start {first} is after end {last}")
    return Period(first, last)


def label(start: date, end: date) -> str:
    """ "January 5, 2024", "January 5–10, 2024", "January 2024", "January–February 2024",
    "January 20 – February 3, 2024"."""
    if start.day == 1 and end.day == _last_day(end.year, end.month):
        if (start.year, start.month) == (end.year, end.month):
            return f"{start:%B %Y}"
        if start.year == end.year:
            return f"{start:%B}–{end:%B %Y}"
        return f"{start:%B %Y}–{end:%B %Y}"
    if start == end:
        return f"{start:%B} {start.day}, {start.year}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start:%B} {start.day}–{end.day}, {start.year}"
    if start.year == end.year:
        return f"{start:%B} {start.day} – {end:%B} {end.day}, {end.year}"
    return f"{start:%B} {start.day}, {start.year} – {end:%B} {end.day}, {end.year}"


def coverage_note(period: Period, first_key: int | None, last_key: int | None) -> str | None:
    """When the data covers less than the period asked (it ends February 29 but the question
    runs to March 10), the dates that were actually counted; None when it covers all of it."""
    if first_key is None or last_key is None:
        return None
    first, last = from_key(first_key), from_key(last_key)
    if first <= period.start and last >= period.end:
        return None
    return (f"the loaded data only covers {label(max(first, period.start), min(last, period.end))} "
            f"of the {period.label} asked about")  # fmt: skip


def date_key(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def from_key(key: int) -> date:
    return date(key // 10000, key // 100 % 100, key % 100)


def _parse(value, name: str, *, end_of_month: bool) -> tuple[date, bool]:
    if isinstance(value, datetime):
        return value.date(), False
    if isinstance(value, date):
        return value, False
    text = str(value if value is not None else "").strip()
    try:
        is_date = (text.isdigit() and len(text) == 8) or text.count("-") == 2
        if is_date and (match := DATE.fullmatch(text)):
            return date(*(int(g) for g in match.groups())), False
        if match := MONTH.fullmatch(text):
            year, month = (int(g) for g in match.groups())
            if 1 <= month <= 12:
                day = _last_day(year, month) if end_of_month else 1
                return date(year, month, day), True
    except ValueError:
        pass
    raise ValueError(f"{name} must be a date like 2024-01-05 or a month like 202401, got {value!r}")


def _month_end(day: date) -> date:
    return date(day.year, day.month, _last_day(day.year, day.month))


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]
