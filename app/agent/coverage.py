"""Which months each data set holds, read from Cosmos DB when the agent starts, so the prompt
never goes stale when teammates load another month."""

from __future__ import annotations

import calendar
import logging

log = logging.getLogger(__name__)

MIN_REPORTS_PER_MONTH = 10  # ASRS exports include a few stray reports from other months
UNKNOWN = "unknown (the data service could not be reached; report what the tools return)"


def route_months(container) -> list[int]:
    query = "SELECT DISTINCT VALUE c.month_key FROM c"
    return sorted(set(container.query_items(query, enable_cross_partition_query=True)))


def asrs_months(container) -> list[int]:
    """Months with at least MIN_REPORTS_PER_MONTH reports (month_key is the partition key)."""
    months = route_months(container)
    kept = []
    for month in months:
        count = list(container.query_items("SELECT VALUE COUNT(1) FROM c", partition_key=month))
        if count and count[0] >= MIN_REPORTS_PER_MONTH:
            kept.append(month)
    return kept


def route_details(container) -> str:
    """Whether route_summaries has delay causes and best departure hours (from vw_route_summary)."""
    def count(where: str) -> int:
        query = f"SELECT VALUE COUNT(1) FROM c WHERE {where}"
        return next(iter(container.query_items(query, enable_cross_partition_query=True)), 0)

    total = count("true")
    causes = count("IS_OBJECT(c.delay_causes_min)")
    hours = count("IS_DEFINED(c.best_departure_hours)")
    if not causes and not hours:
        return "not loaded yet"
    if causes == hours == total:
        return "loaded"
    return f"delay causes in {causes} of {total} route-months, best departure hours in {hours}"


def describe_months(months: list[int]) -> str:
    """[202401, 202402] -> "January 2024 to February 2024 (202401-202402)"."""
    if not months:
        return "none loaded"
    if _contiguous(months):
        first, last = months[0], months[-1]
        if first == last:
            return f"{_name(first)} only ({first})"
        return f"{_name(first)} to {_name(last)} ({first}-{last})"
    return ", ".join(f"{_name(m)} ({m})" for m in months)


def flight_status() -> str:
    """Whether Azure SQL is configured. Does not connect: that would wake a paused database."""
    from app.sql import sql_settings

    if sql_settings() is None:
        return "not configured"
    return "available (the first lookup can take a minute while the database wakes up)"


def load_coverage(
    route_container=None, asrs_container=None, network=None, flights=flight_status
) -> dict[str, str]:
    """{"routes", "route_details", "asrs", "network", "flights"} for the prompt; UNKNOWN for a
    source that fails.
    network: a callable returning the graph status (default route_network.network_status)."""
    from app.asrs import store

    coverage = {}
    for key, reader, container, open_default in (
        ("routes", lambda c: describe_months(route_months(c)), route_container,
         store.route_container),
        ("route_details", route_details, route_container, store.route_container),
        ("asrs", lambda c: describe_months(asrs_months(c)), asrs_container, store.asrs_container),
    ):  # fmt: skip
        try:
            coverage[key] = reader(container or open_default())
        except Exception as e:  # Cosmos unreachable: the agent still starts
            log.warning("Could not read %s coverage: %s", key, e)
            coverage[key] = UNKNOWN
    if network is None:
        from app.tools.route_network import network_status as network
    coverage["network"] = network()
    coverage["flights"] = flights()
    return coverage


def _name(month: int) -> str:
    return f"{calendar.month_name[month % 100]} {month // 100}"


def _contiguous(months: list[int]) -> bool:
    index = [m // 100 * 12 + m % 100 for m in months]
    return index == list(range(index[0], index[0] + len(index)))
