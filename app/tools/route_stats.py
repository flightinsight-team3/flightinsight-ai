"""Route statistics for whole months (Cosmos route_summaries) or any dates (Azure SQL).

get_route_delay_stats: one route (airport codes) and months; the team's NoSQL route query.
It reuses the app's Cosmos connection (key or `az login`) and validates its input,
because the arguments come from an LLM.
get_city_route_stats: city names or codes; a city with several airports ("New York": EWR, JFK,
LGA) queries every airport pair and adds a combined total per month. For the agent it also
turns delay minutes into shares per cause and names the fields that are not loaded yet
(delay_causes_min and best_departure_hours come from vw_route_summary). Any range that is not
whole months (January 5-10) is added up from the flight rows instead (app.tools.flight_stats),
one result for the whole range.
"""

from __future__ import annotations

import re

from app.names import resolve_airports
from app.tools import flight_stats
from app.tools.period import Period, coverage_note, parse_period
from app.tools.stats import CAUSES, NOT_LOADED, Sums, add_causes, cause_shares
from etl.asrs_parse import parse_month

AIRPORT = re.compile(r"[A-Z]{3}")


def get_route_delay_stats(
    origin: str,
    dest: str,
    start_month: int | str,
    end_month: int | str | None = None,
    *,
    container=None,
) -> list[dict]:
    """One route_summaries document per month for origin → dest, oldest first.

    end_month defaults to start_month. Returns [] when the route or months are not loaded.
    Each document has totals and by_airline stats (flights, on_time_rate, avg_arr_delay_min,
    cancel_rate, ...), see cosmos/schemas/route_summary.schema.json.
    """
    origin, dest = airport(origin, "origin"), airport(dest, "dest")
    start = month(start_month, "start_month")
    end = month(end_month, "end_month") if end_month not in (None, "") else start
    if start > end:
        raise ValueError(f"start_month {start} is after end_month {end}")
    if container is None:
        from app.asrs.store import route_container

        container = route_container()

    query = (
        "SELECT * FROM c WHERE c.origin = @origin AND c.dest = @dest "
        "AND c.month_key >= @start AND c.month_key <= @end ORDER BY c.month_key"
    )
    parameters = [
        {"name": "@origin", "value": origin},
        {"name": "@dest", "value": dest},
        {"name": "@start", "value": start},
        {"name": "@end", "value": end},
    ]
    docs = container.query_items(query, parameters=parameters, partition_key=origin)
    return [{k: v for k, v in doc.items() if not k.startswith("_")} for doc in docs]


def get_city_route_stats(
    origin: str,
    dest: str,
    start: int | str,
    end: int | str | None = None,
    *,
    lookup=get_route_delay_stats,
    fetch=None,
) -> dict:
    """Route stats between two cities or airports for whole months or any dates.

    start/end: dates (2024-01-05) or months (202401), see period.parse_period.
    Whole months: {"period", "origin_airports", "dest_airports", "routes": [one document per
    route and month, with delay_causes_share and not_loaded], and, when more than one airport
    pair is involved, "combined_by_month": flight-weighted totals and causes per month, and,
    when more than one month or more than one airport pair is involved, "whole_period": totals
    for everything asked, per route and per airline (so the LLM never adds airlines up)}.
    Other ranges: the same keys, with one entry per route for the whole range and "combined"
    (totals and by_airline across the routes) instead of "combined_by_month" and
    "whole_period" (fetch: SQL runner for tests)."""
    origins, dests = resolve_airports(origin), resolve_airports(dest)
    pairs = [(o, d) for o in origins for d in dests if o != d]
    if not pairs:
        raise ValueError(f"origin and dest are the same airport ({origins[0]})")
    period = parse_period(start, end)
    result: dict = {"period": period.label, "origin_airports": origins, "dest_airports": dests}
    if not period.whole_months:
        return result | _routes_by_dates(period, pairs, fetch)
    routes = [describe(doc) for o, d in pairs
              for doc in lookup(o, d, period.start_month, period.end_month)]  # fmt: skip
    result["routes"] = routes
    if len(pairs) > 1:
        result["combined_by_month"] = combine_by_month(routes)
    if (period.start_month != period.end_month or len(pairs) > 1) and routes:
        result["whole_period"] = combine_whole_period(routes, period.label)
    return result


def _routes_by_dates(period: Period, pairs: list[tuple[str, str]], fetch) -> dict:
    """One document-shaped entry per route for the whole date range, from Azure SQL."""
    origins = sorted({o for o, _ in pairs})
    dests = sorted({d for _, d in pairs})
    found = flight_stats.route_stats(period, origins, dests, fetch=fetch)
    routes, everything, causes = [], Sums(), {key: 0.0 for key in CAUSES}
    by_airline: dict[str, Sums] = {}
    for (o, d), route in sorted(found["routes"].items()):
        if (o, d) not in pairs:
            continue
        totals = Sums()
        for airline in route["by_airline"]:
            totals.add(airline)
            everything.add(airline)
            by_airline.setdefault(airline["carrier_code"], Sums()).add(airline)
        add_causes(causes, route["delay_causes_min"])
        p90 = route.get("p90_arr_delay_min")
        routes.append(describe({
            "id": f"{o}-{d}", "origin": o, "dest": d, "period": period.label,
            "totals": {**totals.stats(), "p90_arr_delay_min": round(p90, 1) if p90 else None},
            "by_airline": [{"carrier_code": a["carrier_code"], **_one(a)}
                           for a in sorted(route["by_airline"], key=lambda a: -a["flights"])],
            "delay_causes_min": {key: route["delay_causes_min"].get(key, 0) for key in CAUSES},
            "best_departure_hours": flight_stats.best_hours(route["hours"]),
        }))  # fmt: skip
    result: dict = {"routes": routes}
    if len(pairs) > 1 and routes:
        result["combined"] = {
            "routes": [r["id"] for r in routes], **everything.stats(),
            "delay_causes_share": _shares(causes),
            "by_airline": sorted(
                ({"carrier_code": code, **s.stats()} for code, s in by_airline.items()),
                key=lambda a: -a["flights"],
            ),
        }  # fmt: skip
    note = coverage_note(period, *found["dates"])
    if note and routes:
        result["data_note"] = note
    return result


def _one(stats: dict) -> dict:
    sums = Sums()
    sums.add(stats)
    return sums.stats()


DETAIL_FIELDS = ("delay_causes_min", "best_departure_hours")


def describe(doc: dict) -> dict:
    """A route document for the LLM: delay causes as shares, and which details are missing.

    best_departure_hours stays per route: the hours of different airport pairs cannot be
    combined without the hourly data."""
    doc = dict(doc)
    minutes: dict[str, float] = {}
    if add_causes(minutes, doc.get("delay_causes_min")):
        doc["delay_causes_share"] = _shares(minutes)
    missing = [f for f in DETAIL_FIELDS if f not in doc]  # null = too few flights, not missing
    if missing:
        doc["not_loaded"] = missing
    return doc


def combine_by_month(routes: list[dict]) -> list[dict]:
    """Flight-weighted totals of several routes, one entry per month, with their delay causes
    added up (or NOT_LOADED when no route of that month has them)."""
    by_month: dict[int, Sums] = {}
    ids: dict[int, list[str]] = {}
    causes: dict[int, dict[str, float]] = {}
    loaded: set[int] = set()
    for doc in routes:
        m = doc["month_key"]
        by_month.setdefault(m, Sums()).add(doc.get("totals") or {})
        ids.setdefault(m, []).append(doc.get("id", ""))
        if add_causes(causes.setdefault(m, {}), doc.get("delay_causes_min")):
            loaded.add(m)
    return [
        {"month_key": m, "routes": ids[m], **by_month[m].stats(),
         "delay_causes_share": _shares(causes[m]) if m in loaded else NOT_LOADED}
        for m in sorted(by_month)
    ]  # fmt: skip


def combine_whole_period(routes: list[dict], label: str) -> dict:
    """Totals over every month asked, so the LLM never adds months up itself: all routes
    together, each route, and each airline (across all routes), flight-weighted."""
    everything, causes, loaded = Sums(), {}, False
    by_route: dict[str, Sums] = {}
    by_airline: dict[str, Sums] = {}
    for doc in routes:
        everything.add(doc.get("totals") or {})
        route = f"{doc['origin']}-{doc['dest']}" if "origin" in doc else str(doc.get("id", ""))[:7]
        by_route.setdefault(route, Sums()).add(doc.get("totals") or {})
        for airline in doc.get("by_airline") or []:
            by_airline.setdefault(airline["carrier_code"], Sums()).add(airline)
        loaded = add_causes(causes, doc.get("delay_causes_min")) or loaded
    return {
        "period": label,
        "months": sorted({doc["month_key"] for doc in routes}),
        **everything.stats(),
        "delay_causes_share": _shares(causes) if loaded else NOT_LOADED,
        "by_route": [{"route": key, **s.stats()} for key, s in sorted(by_route.items())],
        "by_airline": sorted(
            ({"carrier_code": code, **s.stats()} for code, s in by_airline.items()),
            key=lambda a: -a["flights"],
        ),
    }


def _shares(minutes: dict[str, float]) -> dict | str:
    return cause_shares(minutes) or "no delay minutes in this period"


def airport(value: str, name: str) -> str:
    code = str(value or "").strip().upper()
    if not AIRPORT.fullmatch(code):
        raise ValueError(f"{name} must be a 3-letter IATA airport code like ORD, got {value!r}")
    return code


def month(value: int | str, name: str) -> int:
    parsed = parse_month(str(value))
    if parsed is None:
        raise ValueError(f"{name} must be a month like 202401, got {value!r}")
    return parsed
