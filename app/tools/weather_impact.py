"""get_weather_impact: how weather at the departure airport changes delays, from Azure SQL.

dbo.vw_weather_impact (sql/FlightInsight/Views/) has one row per month and weather condition
at the origin in the scheduled departure hour: Snow, Thunderstorm, Fog / low visibility, Rain,
High wind, Clear / other, or No observation (no weather station). This tool adds the months
together and compares every condition with clear weather, so the LLM never does the
arithmetic. All 30 airports are counted together; the view has no per-airport split.
"""

from __future__ import annotations

from app.sql import fetch_rows
from app.tools.route_stats import month
from app.tools.stats import ratio

QUERY = (
    "SELECT month_key, origin_condition, flights, cancel_rate, on_time_rate, "
    "avg_dep_delay_min, avg_arr_delay_min FROM dbo.vw_weather_impact "
    "WHERE month_key >= ? AND month_key <= ?"
)
BASELINE = "Clear / other"
RATES = ("cancel_rate", "on_time_rate", "avg_dep_delay_min", "avg_arr_delay_min")


def get_weather_impact(
    start_month: int | str, end_month: int | str | None = None, *, connect=None
) -> dict:
    """Delays and cancellations per weather condition, worst average arrival delay first, each
    with the difference from clear weather. Months are combined weighted by flights."""
    start = month(start_month, "start_month")
    end = month(end_month, "end_month") if end_month not in (None, "") else start
    if start > end:
        raise ValueError(f"start_month {start} is after end_month {end}")
    rows = fetch_rows(QUERY, start, end, opener=connect)

    combined: dict[str, dict] = {}
    for row in rows:
        group = combined.setdefault(row["origin_condition"], {"flights": 0, "months": set()})
        flights = row["flights"] or 0
        group["flights"] += flights
        group["months"].add(row["month_key"])
        for key in RATES:
            if row.get(key) is not None:
                group[key] = group.get(key, 0) + row[key] * flights
                group[f"{key}_weight"] = group.get(f"{key}_weight", 0) + flights

    conditions = []
    for name, group in combined.items():
        result = {"condition": name, "flights": group["flights"]}
        for key in RATES:
            digits = 1 if key.endswith("_min") else 4
            result[key] = ratio(group.get(key, 0), group.get(f"{key}_weight", 0), digits)
        conditions.append(result)
    _compare_with_clear(conditions)
    conditions.sort(key=lambda c: -(c["avg_arr_delay_min"] or 0))
    return {
        "months": sorted({m for g in combined.values() for m in g["months"]}),
        "scope": "flights between the 30 busiest US airports; weather at the departure "
        "airport in the scheduled departure hour",
        "baseline": BASELINE,
        "conditions": conditions,
    }


def _compare_with_clear(conditions: list[dict]) -> None:
    clear = next((c for c in conditions if c["condition"] == BASELINE), None)
    if clear is None:
        return
    for c in conditions:
        if c is clear or c["condition"] == "No observation":
            continue
        for key, label, digits in (
            ("avg_arr_delay_min", "extra_arr_delay_min_vs_clear", 1),
            ("on_time_rate", "on_time_rate_change_vs_clear", 4),
            ("cancel_rate", "cancel_rate_change_vs_clear", 4),
        ):
            if c[key] is not None and clear[key] is not None:
                c[label] = round(c[key] - clear[key], digits)
