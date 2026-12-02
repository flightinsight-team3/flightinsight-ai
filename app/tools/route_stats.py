"""Route statistics from Cosmos route_summaries.

get_route_delay_stats: one route (airport codes); the team's NoSQL route query.
It reuses the app's Cosmos connection (key or `az login`) and validates its input,
because the arguments come from an LLM.
get_city_route_stats: city names or codes; a city with several airports ("New York": EWR, JFK,
LGA) queries every airport pair and adds a combined total per month. For the agent it also
turns delay minutes into shares per cause and names the fields that are not loaded yet
(delay_causes_min and best_departure_hours come from vw_route_summary).
"""

from __future__ import annotations

import re

from app.names import resolve_airports
from app.tools.stats import NOT_LOADED, Sums, add_causes, cause_shares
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
    start_month: int | str,
    end_month: int | str | None = None,
    *,
    lookup=get_route_delay_stats,
) -> dict:
    """Route stats between two cities or airports.

    Returns {"origin_airports", "dest_airports", "routes": [documents with delay_causes_share
    and not_loaded], and, when more than one airport pair is involved, "combined_by_month":
    flight-weighted totals and summed delay causes per month}."""
    origins, dests = resolve_airports(origin), resolve_airports(dest)
    pairs = [(o, d) for o in origins for d in dests if o != d]
    if not pairs:
        raise ValueError(f"origin and dest are the same airport ({origins[0]})")
    routes = [describe(doc) for o, d in pairs for doc in lookup(o, d, start_month, end_month)]
    result: dict = {"origin_airports": origins, "dest_airports": dests, "routes": routes}
    if len(pairs) > 1:
        result["combined_by_month"] = combine_by_month(routes)
    return result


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


def _shares(minutes: dict[str, float]) -> dict | str:
    return cause_shares(minutes) or "no delay minutes this month"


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
