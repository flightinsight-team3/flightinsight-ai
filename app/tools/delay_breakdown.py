"""get_delay_breakdown: rank airlines or airports by delays, from Cosmos route_summaries.

Each route document has totals and per-airline stats for one route and month. This tool adds
them up across all routes, weighting rates by flights, so the LLM never does the arithmetic.
Only flights between the 30 busiest US airports are in the data.

Airport rankings also show each airport's delay causes (share of delay minutes); airline
rankings cannot, because route_summaries records causes per route, not per airline.
"""

from __future__ import annotations

from app.names import AIRPORTS, airline_name
from app.tools.route_stats import month
from app.tools.stats import NOT_LOADED, Sums, add_causes, cause_shares

GROUPS = ("airline", "origin", "dest")
METRICS = ("avg_arr_delay_min", "on_time_rate", "cancel_rate")
DEFAULT_MIN_FLIGHTS = 100
MAX_TOP_N = 30


def get_delay_breakdown(
    by: str,
    start_month: int | str,
    end_month: int | str | None = None,
    metric: str = "avg_arr_delay_min",
    order: str = "worst",
    top_n: int = 10,
    min_flights: int = DEFAULT_MIN_FLIGHTS,
    *,
    container=None,
) -> dict:
    """Airlines (by="airline"), departure airports ("origin") or arrival airports ("dest")
    ranked by metric, worst or best first. Groups with fewer than min_flights are left out."""
    if by not in GROUPS:
        raise ValueError(f"by must be one of {GROUPS}, got {by!r}")
    if metric not in METRICS:
        raise ValueError(f"metric must be one of {METRICS}, got {metric!r}")
    if order not in ("worst", "best"):
        raise ValueError(f"order must be 'worst' or 'best', got {order!r}")
    if not isinstance(top_n, int) or not 1 <= top_n <= MAX_TOP_N:
        raise ValueError(f"top_n must be an integer from 1 to {MAX_TOP_N}, got {top_n!r}")
    start = month(start_month, "start_month")
    end = month(end_month, "end_month") if end_month not in (None, "") else start
    if start > end:
        raise ValueError(f"start_month {start} is after end_month {end}")
    if container is None:
        from app.asrs.store import route_container

        container = route_container()

    query = (
        "SELECT c.origin, c.dest, c.month_key, c.totals, c.by_airline, c.delay_causes_min FROM c "
        "WHERE c.month_key >= @start AND c.month_key <= @end"
    )
    parameters = [{"name": "@start", "value": start}, {"name": "@end", "value": end}]
    docs = container.query_items(query, parameters=parameters, enable_cross_partition_query=True)

    groups: dict[str, Sums] = {}
    causes: dict[str, dict[str, float]] = {}
    months: set[int] = set()
    for doc in docs:
        months.add(doc["month_key"])
        if by == "airline":
            for stats in doc.get("by_airline") or []:
                groups.setdefault(stats["carrier_code"], Sums()).add(stats)
        else:
            groups.setdefault(doc[by], Sums()).add(doc.get("totals") or {})
            if isinstance(doc.get("delay_causes_min"), dict):
                add_causes(causes.setdefault(doc[by], {}), doc["delay_causes_min"])

    rows = [
        {**_label(key, by), **s.stats(), **_causes(causes, key, by)}
        for key, s in groups.items()
        if s.flights >= min_flights
    ]
    rows = [r for r in rows if r[metric] is not None]
    worst_first = metric != "on_time_rate"  # a low on-time rate is bad, a high delay is bad
    rows.sort(key=lambda r: r[metric], reverse=worst_first == (order == "worst"))
    return {
        "by": by,
        "metric": metric,
        "order": order,
        "months": sorted(months),
        "groups_compared": len(rows),
        "min_flights": min_flights,
        "scope": "flights between the 30 busiest US airports",
        "delay_causes": _causes_note(by, causes),
        "ranking": rows[:top_n],
    }


def _causes(causes: dict[str, dict[str, float]], key: str, by: str) -> dict:
    if by == "airline" or key not in causes:
        return {}
    return {"delay_causes_share": cause_shares(causes[key]) or "no delay minutes"}


def _causes_note(by: str, causes: dict) -> str:
    if by == "airline":
        return "not available per airline (recorded per route only)"
    if not causes:
        return NOT_LOADED
    return "share of delay minutes per cause; BTS records causes only for flights 15+ min late"


def _label(key: str, by: str) -> dict:
    if by == "airline":
        return {"code": key, "name": airline_name(key)}
    city, airport = AIRPORTS.get(key, (key, key))
    return {"code": key, "name": f"{airport}, {city}"}
