"""get_flight_schedule: which flights flew a route, and when, from dbo.vw_flights in Azure SQL.

For "what flights go from Boston to Washington" or "when are the morning flights": each
airline and flight number with its scheduled local departure and arrival time, flight time
and how many days it flew in the dates asked, plus a summary (flights per day, airlines,
first and last departure) so an answer can start short. These are the historical BTS
schedules of the loaded months, not current or bookable flights.

Times: sched_dep_local is the departure in the origin's local time; arrivals are stored in
UTC and shown in the destination's local time (app.names.local_time), so the LLM never
converts time zones. A flight number whose departure moved by a few minutes on some days is
one row, at the time it flew most often.
"""

from __future__ import annotations

from datetime import datetime

from app.names import airline_name, local_time, resolve_airports
from app.tools import flight_stats
from app.tools.flight_lookup import airline_code
from app.tools.period import Period, coverage_note, from_key, label, parse_period

SAME_FLIGHT_MINUTES = 15  # one flight number departing within this much is the same flight
MAX_ROWS = 200

QUERY = """
SELECT carrier_code, flight_number, origin, dest,
       DATEPART(hour, sched_dep_local) * 60 + DATEPART(minute, sched_dep_local) AS dep_minute,
       COUNT(DISTINCT date_key) AS days, COUNT(*) AS flights,
       MIN(sched_dep_utc) AS first_dep_utc, MIN(sched_arr_utc) AS first_arr_utc,
       MIN(sched_dep_local) AS first_dep_local,
       MIN(DATEDIFF(minute, sched_dep_utc, sched_arr_utc)) AS minutes,
       MIN(date_key) AS first_date_key, MAX(date_key) AS last_date_key
FROM dbo.vw_flights
WHERE {where}
GROUP BY carrier_code, flight_number, origin, dest,
         DATEPART(hour, sched_dep_local) * 60 + DATEPART(minute, sched_dep_local)"""


def get_flight_schedule(
    origin: str,
    dest: str,
    start: int | str | None = None,
    end: int | str | None = None,
    airline: str | None = None,
    *,
    fetch=None,
) -> dict:
    """Scheduled flights from origin to dest (airport codes or cities), earliest first.

    start/end: dates (2024-01-15) or months (202401), see period.parse_period; without them
    every loaded day counts. airline (optional): carrier code or name.
    Returns {"period", "origin_airports", "dest_airports", "days", "flights",
    "flights_per_day", "airlines", "first_departure", "last_departure", "schedule", "note"}."""
    origins, dests = resolve_airports(origin), resolve_airports(dest)
    if not [(o, d) for o in origins for d in dests if o != d]:
        raise ValueError(f"origin and dest are the same airport ({origins[0]})")
    asked = parse_period(start, end) if start not in (None, "") else None
    where = f"origin IN ({_marks(origins)}) AND dest IN ({_marks(dests)})"
    params: list = [*origins, *dests]
    if asked:
        where += " AND date_key >= ? AND date_key <= ?"
        params += [asked.start_key, asked.end_key]
    carrier = airline_code(airline) if airline not in (None, "") else None
    if carrier:
        where += " AND carrier_code = ?"
        params.append(carrier)
    (rows,) = (fetch or flight_stats.default_fetch)([(QUERY.format(where=where), tuple(params))])

    first, last = flight_stats.dates_counted(rows)
    if not rows or not first or not last:
        return {"period": asked.label if asked else "loaded data", "origin_airports": origins,
                "dest_airports": dests, "schedule": []}  # fmt: skip
    counted = Period(from_key(first), from_key(last))
    days = (counted.end - counted.start).days + 1
    flights = schedule_rows(rows)
    total = sum(r["flights"] for r in rows)
    by_airline: dict[str, int] = {}
    for r in rows:
        by_airline[r["carrier_code"]] = by_airline.get(r["carrier_code"], 0) + r["flights"]
    result = {
        "period": asked.label if asked else label(counted.start, counted.end),
        "origin_airports": origins,
        "dest_airports": dests,
        "days": days,
        "flights": total,
        "flights_per_day": round(total / days, 1),
        "airlines": [{"airline": airline_name(code), "flights": n}
                     for code, n in sorted(by_airline.items(), key=lambda a: -a[1])],
        "first_departure": _summary(flights[0], days),
        "last_departure": _summary(flights[-1], days),
        "schedule_rows": len(flights),
        "schedule": flights[:MAX_ROWS],
        "note": "historical BTS schedule of these dates, not current flights; scheduled "
                "local times; days_flown counts the days each flight flew in these dates",
    }  # fmt: skip
    if len(flights) > MAX_ROWS:
        result["schedule_note"] = f"only the first {MAX_ROWS} of {len(flights)} rows are listed"
    if asked and (note := coverage_note(asked, first, last)):
        result["data_note"] = note
    return result


def schedule_rows(rows: list[dict]) -> list[dict]:
    """One row per flight (airline, number, route), earliest departure first. Departure times
    of one flight within SAME_FLIGHT_MINUTES are merged, keeping the most flown time."""
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (row["carrier_code"], row["flight_number"], row["origin"], row["dest"])
        groups.setdefault(key, []).append(row)
    flights = []
    for (carrier, number, origin, dest), found in groups.items():
        for cluster in _clusters(found):
            main = max(cluster, key=lambda r: (r["days"], -r["dep_minute"]))
            flights.append((main["dep_minute"], {
                "airline": airline_name(carrier),
                "flight": f"{carrier} {number}",
                "origin": origin,
                "dest": dest,
                "departure": _departure(main),
                "arrival": _arrival(main),
                "flight_time": _duration(main.get("minutes")),
                "days_flown": sum(r["days"] for r in cluster),
            }))  # fmt: skip
    return [row for _, row in sorted(flights, key=lambda f: (f[0], f[1]["flight"]))]


def _summary(flight: dict, days: int) -> str:
    """ "5:55 AM PST (AS 280 to EWR, flew 6 of 60 days)": a first or last flight that flew only
    on some days must not read like the daily first flight."""
    return (f"{flight['departure']} ({flight['flight']} to {flight['dest']}, "
            f"flew {flight['days_flown']} of {days} days)")  # fmt: skip


def _clusters(rows: list[dict]) -> list[list[dict]]:
    rows = sorted(rows, key=lambda r: r["dep_minute"])
    clusters: list[list[dict]] = []
    for row in rows:
        if clusters and row["dep_minute"] - clusters[-1][-1]["dep_minute"] <= SAME_FLIGHT_MINUTES:
            clusters[-1].append(row)
        else:
            clusters.append([row])
    return clusters


def _departure(row: dict) -> str:
    """Local departure time with the origin's zone: "5:40 AM EST"."""
    shown = local_time(row.get("first_dep_utc"), row["origin"])
    zone = f" {shown.rsplit(' ', 1)[1]}" if shown else ""
    return f"{_clock(row['dep_minute'])}{zone}"


def _arrival(row: dict) -> str | None:
    """Local arrival time at the destination, "+1 day" when it lands the next day."""
    shown = local_time(row.get("first_arr_utc"), row["dest"])
    if not shown:
        return None
    day, clock = shown.split(" ", 1)
    departed = row.get("first_dep_local")  # a datetime, or ISO text from fetch_many
    departed = departed.isoformat() if isinstance(departed, datetime) else str(departed or "")
    if departed and day > departed[:10]:
        return f"{clock} (+1 day)"
    return clock


def _clock(minute: int) -> str:
    hour, minutes = divmod(int(minute), 60)
    return f"{hour % 12 or 12}:{minutes:02d} {'AM' if hour < 12 else 'PM'}"


def _duration(minutes) -> str | None:
    if minutes is None:
        return None
    hours, rest = divmod(int(minutes), 60)
    return f"{hours}h {rest:02d}m" if hours else f"{rest}m"


def _marks(values: list) -> str:
    return ", ".join("?" for _ in values)
