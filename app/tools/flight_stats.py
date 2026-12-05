"""Statistics for any date range, added up from the flight rows in Azure SQL (dbo.vw_flights).

The monthly Cosmos route_summaries documents answer whole months; these queries answer every
other range (January 5-10) with the same definitions: is_completed and is_on_time come from
vw_flights, rates are weighted by completed flights, delay causes come from
fact_flight_delay_causes (BTS records them only for arrivals 15+ minutes late), and the best
departure hours follow vw_route_summary (3 hours, at least 3 completed flights each).

Each function returns plain dicts shaped like the Cosmos documents, so the tools add them up
with the same code (app.tools.stats.Sums). All values come in as query parameters.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from app.tools.period import Period, from_key

MEASURES = (
    "COUNT(*) AS flights, SUM(is_cancelled) AS cancelled, SUM(is_diverted) AS diverted, "
    "SUM(is_completed) AS completed, SUM(is_on_time) AS on_time, "
    "SUM(CASE WHEN is_completed = 1 THEN 1.0 * arr_delay_min END) AS arr_delay_total, "
    "MIN(date_key) AS first_date_key, MAX(date_key) AS last_date_key"
)
IN_PERIOD = "date_key >= ? AND date_key <= ?"
GROUP_COLUMNS = {"airline": "carrier_code", "origin": "origin", "dest": "dest"}
BEST_HOURS = 3
MIN_HOUR_FLIGHTS = 3  # completed flights an hour needs to count (as in vw_route_summary)

Fetch = Callable[[list[tuple[str, tuple]]], list[list[dict]]]


def default_fetch(queries: list[tuple[str, tuple]]) -> list[list[dict]]:
    from app.sql import fetch_many

    return fetch_many(queries)


def stats(row: dict) -> dict:
    """A measures row -> the stats fields of a Cosmos document (unrounded rates)."""
    flights, completed = row["flights"] or 0, row["completed"] or 0
    return {
        "flights": flights,
        "cancelled": row["cancelled"] or 0,
        "diverted": row["diverted"] or 0,
        "completed_flights": completed,
        "on_time_rate": (row["on_time"] or 0) / completed if completed else None,
        "avg_arr_delay_min": (row["arr_delay_total"] or 0) / completed if completed else None,
        "cancel_rate": (row["cancelled"] or 0) / flights if flights else None,
    }


def dates_counted(rows: list[dict]) -> tuple[int | None, int | None]:
    """First and last date_key with flights in measures rows."""
    firsts = [r["first_date_key"] for r in rows if r.get("first_date_key")]
    lasts = [r["last_date_key"] for r in rows if r.get("last_date_key")]
    return (min(firsts) if firsts else None, max(lasts) if lasts else None)


# ── route statistics ────────────────────────────────────────────────────────────────────


def route_stats(
    period: Period, origins: list[str], dests: list[str], *, fetch: Fetch | None = None
) -> dict:
    """{(origin, dest): {"by_airline": [stats + carrier_code], "delay_causes_min": {...},
    "hours": {hour: (completed, on_time)}, "p90_arr_delay_min": float}} plus "dates":
    (first, last date_key with flights)."""
    where = f"{IN_PERIOD} AND origin IN ({_marks(origins)}) AND dest IN ({_marks(dests)})"
    params = (period.start_key, period.end_key, *origins, *dests)
    airlines, causes, hours, p90 = (fetch or default_fetch)([
        (f"SELECT origin, dest, carrier_code, {MEASURES} FROM dbo.vw_flights WHERE {where} "
         "GROUP BY origin, dest, carrier_code", params),
        (f"SELECT f.origin, f.dest, c.cause_code, SUM(c.delay_minutes) AS minutes "
         f"FROM dbo.vw_flights AS f JOIN dbo.fact_flight_delay_causes AS c "
         f"ON c.flight_id = f.flight_id WHERE {_prefixed(where)} "
         "GROUP BY f.origin, f.dest, c.cause_code", params),
        (f"SELECT origin, dest, dep_local_hour, SUM(is_completed) AS completed, "
         f"SUM(is_on_time) AS on_time FROM dbo.vw_flights WHERE {where} "
         "GROUP BY origin, dest, dep_local_hour", params),
        (f"SELECT DISTINCT origin, dest, PERCENTILE_CONT(0.9) WITHIN GROUP "
         f"(ORDER BY arr_delay_min) OVER (PARTITION BY origin, dest) AS p90_arr_delay_min "
         f"FROM dbo.vw_flights WHERE is_completed = 1 AND {where}", params),
    ])  # fmt: skip

    routes: dict = defaultdict(lambda: {"by_airline": [], "delay_causes_min": {}, "hours": {}})
    for row in airlines:
        routes[(row["origin"], row["dest"])]["by_airline"].append(
            {"carrier_code": row["carrier_code"], **stats(row)}
        )
    for row in causes:
        route = routes[(row["origin"], row["dest"])]
        route["delay_causes_min"][row["cause_code"]] = row["minutes"] or 0
    for row in hours:
        route = routes[(row["origin"], row["dest"])]
        route["hours"][row["dep_local_hour"]] = (row["completed"] or 0, row["on_time"] or 0)
    for row in p90:
        routes[(row["origin"], row["dest"])]["p90_arr_delay_min"] = row["p90_arr_delay_min"]
    found = {pair: route for pair, route in routes.items() if route["by_airline"]}
    return {"routes": found, "dates": dates_counted(airlines)}


def best_hours(hours: dict[int, tuple[int, int]]) -> list[int] | None:
    """The BEST_HOURS local departure hours with the best on-time rate (ties: more flights),
    in clock order; None when no hour has MIN_HOUR_FLIGHTS completed flights."""
    ranked = sorted(
        ((on_time / completed, completed, hour) for hour, (completed, on_time) in hours.items()
         if completed >= MIN_HOUR_FLIGHTS),
        reverse=True,
    )  # fmt: skip
    return sorted(hour for _, _, hour in ranked[:BEST_HOURS]) or None


# ── rankings and the route network ──────────────────────────────────────────────────────


def group_stats(
    period: Period, by: str, *, with_causes: bool = False, fetch: Fetch | None = None
) -> dict:
    """{"groups": {key: stats}, "causes": {key: {cause: minutes}}, "dates": (first, last)}
    for by = "airline" (carrier code), "origin" or "dest"."""
    column = GROUP_COLUMNS[by]
    params = (period.start_key, period.end_key)
    queries = [(f"SELECT {column} AS group_key, {MEASURES} FROM dbo.vw_flights "
                f"WHERE {IN_PERIOD} GROUP BY {column}", params)]  # fmt: skip
    if with_causes:
        queries.append((
            f"SELECT f.{column} AS group_key, c.cause_code, SUM(c.delay_minutes) AS minutes "
            f"FROM dbo.vw_flights AS f JOIN dbo.fact_flight_delay_causes AS c "
            f"ON c.flight_id = f.flight_id WHERE {_prefixed(IN_PERIOD)} "
            f"GROUP BY f.{column}, c.cause_code", params))  # fmt: skip
    results = (fetch or default_fetch)(queries)
    causes: dict[str, dict[str, float]] = defaultdict(dict)
    for row in results[1] if with_causes else []:
        causes[row["group_key"]][row["cause_code"]] = row["minutes"] or 0
    return {
        "groups": {row["group_key"]: stats(row) for row in results[0]},
        "causes": dict(causes),
        "dates": dates_counted(results[0]),
    }


def pair_stats(period: Period, *, fetch: Fetch | None = None) -> dict:
    """{"pairs": {(origin, dest): stats}, "dates": (first, last)} for every route."""
    (rows,) = (fetch or default_fetch)([
        (f"SELECT origin, dest, {MEASURES} FROM dbo.vw_flights WHERE {IN_PERIOD} "
         "GROUP BY origin, dest", (period.start_key, period.end_key)),
    ])  # fmt: skip
    return {
        "pairs": {(row["origin"], row["dest"]): stats(row) for row in rows},
        "dates": dates_counted(rows),
    }


def route_airlines(
    period: Period, origins: list[str], dests: list[str], *, fetch: Fetch | None = None
) -> dict:
    """{"airlines": {(origin, dest): [(carrier_code, flights)], busiest first},
    "days": days from the first to the last date with flights (None when none)}: which
    airlines fly each route, for the route network's nonstop and connection rows."""
    where = f"{IN_PERIOD} AND origin IN ({_marks(origins)}) AND dest IN ({_marks(dests)})"
    (rows,) = (fetch or default_fetch)([
        (f"SELECT origin, dest, carrier_code, COUNT(*) AS flights, "
         f"MIN(date_key) AS first_date_key, MAX(date_key) AS last_date_key "
         f"FROM dbo.vw_flights WHERE {where} GROUP BY origin, dest, carrier_code",
         (period.start_key, period.end_key, *origins, *dests)),
    ])  # fmt: skip
    airlines: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: -(r["flights"] or 0)):
        airlines[(row["origin"], row["dest"])].append((row["carrier_code"], row["flights"] or 0))
    first, last = dates_counted(rows)
    days = (from_key(last) - from_key(first)).days + 1 if first and last else None
    return {"airlines": dict(airlines), "days": days}


def _marks(values: list) -> str:
    if not values:
        raise ValueError("no airports given")
    return ", ".join("?" for _ in values)


def _prefixed(where: str) -> str:
    """The same filter on vw_flights aliased as f."""
    for column in ("date_key", "origin", "dest"):
        where = where.replace(f"{column} ", f"f.{column} ")
    return where
