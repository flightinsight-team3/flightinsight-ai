"""lookup_flight: status of one flight on one date, from dbo.fn_flight_status in Azure SQL.

fn_flight_status (sql/FlightInsight/Functions/) returns one row per leg, with scheduled and
actual times, delays, status, delay causes and the weather at both airports. This tool checks
the LLM's arguments, runs the function with query parameters and groups each row so the answer
is easy to read. Times are UTC except the scheduled local departure time.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal

from app.names import AIRLINES

# Optional carrier prefix (a carrier code has a letter: AA, B6, 9E), then the number.
FLIGHT = re.compile(r"(?:([A-Z][A-Z0-9]|[0-9][A-Z])\s*)?(\d{1,4})")
QUERY = "SELECT * FROM dbo.fn_flight_status(?, ?, ?)"
CAUSE_COLUMNS = {
    "carrier_delay_min": "airline",
    "weather_delay_min": "weather",
    "nas_delay_min": "air_traffic_system",
    "security_delay_min": "security",
    "late_aircraft_delay_min": "late_aircraft",
}
WEATHER_COLUMNS = {
    "temperature_f": "temperature_f",
    "wind_speed_mph": "wind_speed_mph",
    "visibility_mi": "visibility_mi",
    "present_weather": "conditions",
}


def lookup_flight(
    airline: str, flight_number: str | int, flight_date: str | date, *, connect=None
) -> dict:
    """Legs of airline + flight number on a local departure date (yyyy-mm-dd).

    airline: carrier code (AA) or name (American Airlines, American); flight_number: 100,
    "0100" or "AA 100". Returns {"airline", "airline_name", "flight_number", "date", "legs"};
    "legs" is empty when the flight is not in the loaded data."""
    carrier = airline_code(airline)
    number = flight(flight_number, carrier)
    day = parse_date(flight_date)
    if connect is None:
        from app.sql import connect

    connection = connect()
    try:
        cursor = connection.cursor()
        cursor.execute(QUERY, carrier, number, day)
        columns = [column[0] for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    finally:
        connection.close()
    return {
        "airline": carrier,
        "airline_name": AIRLINES.get(carrier, carrier),
        "flight_number": number,
        "date": day.isoformat(),
        "legs": [leg(row) for row in sorted(rows, key=lambda r: str(r.get("sched_dep_utc")))],
    }


def leg(row: dict) -> dict:
    """One fn_flight_status row, grouped for the LLM."""
    row = {key: _plain(value) for key, value in row.items()}
    causes = {name: row[col] for col, name in CAUSE_COLUMNS.items() if row.get(col) is not None}
    result = {
        "origin": row.get("origin"),
        "origin_city": row.get("origin_city"),
        "dest": row.get("dest"),
        "dest_city": row.get("dest_city"),
        "status": row.get("status"),
        "scheduled_departure_local": row.get("sched_dep_local"),
        "times_utc": {
            "scheduled_departure": row.get("sched_dep_utc"),
            "actual_departure": row.get("actual_dep_utc"),
            "scheduled_arrival": row.get("sched_arr_utc"),
            "actual_arrival": row.get("actual_arr_utc"),
        },
        "departure_delay_min": row.get("dep_delay_min"),
        "arrival_delay_min": row.get("arr_delay_min"),
        "delay_causes_min": causes or None,
        "weather": {
            side: {name: row.get(f"{side}_{col}") for col, name in WEATHER_COLUMNS.items()}
            for side in ("origin", "dest")
        },
    }
    if row.get("cancellation_reason"):
        result["cancellation_reason"] = row["cancellation_reason"]
    return result


def airline_code(value: str) -> str:
    """AA, "aa", "American Airlines" or "American" -> AA."""
    text = str(value or "").strip()
    if text.upper() in AIRLINES:
        return text.upper()
    name = text.casefold()
    exact = [code for code, full in AIRLINES.items() if full.casefold() == name]
    starts = [code for code, full in AIRLINES.items() if full.casefold().startswith(name)]
    found = exact or starts
    if name and len(found) == 1:
        return found[0]
    known = ", ".join(f"{code} ({full})" for code, full in AIRLINES.items())
    raise ValueError(f"Unknown airline {value!r}. Use a carrier code: {known}")


def flight(value: str | int, carrier: str) -> str:
    """100, "0100", "AA100" or "AA 100" -> "100" (BTS flight numbers have no leading zeros)."""
    match = FLIGHT.fullmatch(str(value or "").strip().upper())
    if not match or int(match.group(2)) == 0:
        raise ValueError(f"flight_number must be a number like 100, got {value!r}")
    prefix = match.group(1)
    if prefix and prefix != carrier:
        raise ValueError(f"flight_number {value!r} belongs to {prefix}, not {carrier}")
    return str(int(match.group(2)))


def parse_date(value: str | date) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"date must be yyyy-mm-dd, e.g. 2024-01-15, got {value!r}") from None


def _plain(value):
    """SQL types -> JSON-friendly values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return value
