"""get_weather_impact: how weather at the departure airport changes delays, from Azure SQL.

dbo.vw_weather_impact (sql/FlightInsight/Views/) has one row per month and weather condition
at the origin in the scheduled departure hour: Snow, Thunderstorm, Fog / low visibility, Rain,
High wind, Clear / other, or No observation (no weather station). This tool adds the months
together and compares every condition with clear weather, so the LLM never does the
arithmetic. All 30 airports are counted together; the view has no per-airport split.

Ranges that are not whole months (January 5-10) are counted from the flight rows in
dbo.vw_flights with the same weather rule (DATES_QUERY repeats the view's CASE: keep the two
in step if the view changes).
"""

from __future__ import annotations

from app.sql import fetch_rows
from app.tools.period import coverage_note, parse_period
from app.tools.stats import ratio

QUERY = (
    "SELECT month_key, origin_condition, flights, cancel_rate, on_time_rate, "
    "avg_dep_delay_min, avg_arr_delay_min FROM dbo.vw_weather_impact "
    "WHERE month_key >= ? AND month_key <= ?"
)
# Same columns as QUERY, for any dates; the CASE is the one in dbo.vw_weather_impact.
CONDITION = """CASE
    WHEN origin_is_adverse IS NULL THEN 'No observation'
    WHEN origin_present_weather LIKE '%SN%' THEN 'Snow'
    WHEN origin_present_weather LIKE '%TS%' THEN 'Thunderstorm'
    WHEN origin_present_weather LIKE '%FG%' OR origin_visibility_mi < 1
        THEN 'Fog / low visibility'
    WHEN origin_present_weather LIKE '%RA%' OR origin_present_weather LIKE '%DZ%' THEN 'Rain'
    WHEN origin_wind_speed_mph >= 25 OR origin_wind_gust_mph >= 35 THEN 'High wind'
    ELSE 'Clear / other'
END"""
DATES_QUERY = f"""
SELECT month_key, origin_condition, COUNT(*) AS flights,
       1.0 * SUM(is_cancelled) / COUNT(*) AS cancel_rate,
       1.0 * SUM(is_on_time) / NULLIF(SUM(is_completed), 0) AS on_time_rate,
       AVG(CASE WHEN is_cancelled = 0 THEN 1.0 * dep_delay_min END) AS avg_dep_delay_min,
       AVG(CASE WHEN is_completed = 1 THEN 1.0 * arr_delay_min END) AS avg_arr_delay_min,
       MIN(date_key) AS first_date_key, MAX(date_key) AS last_date_key
FROM dbo.vw_flights
CROSS APPLY (SELECT {CONDITION} AS origin_condition) AS c
WHERE date_key >= ? AND date_key <= ?
GROUP BY month_key, origin_condition"""
BASELINE = "Clear / other"
RATES = ("cancel_rate", "on_time_rate", "avg_dep_delay_min", "avg_arr_delay_min")


def get_weather_impact(start: int | str, end: int | str | None = None, *, connect=None) -> dict:
    """Delays and cancellations per weather condition, worst average arrival delay first, each
    with the difference from clear weather. Months are combined weighted by flights.
    start/end: dates (2024-01-05) or months (202401), see period.parse_period."""
    period = parse_period(start, end)
    if period.whole_months:
        rows = fetch_rows(QUERY, period.start_month, period.end_month, opener=connect)
        note = None
    else:
        rows = fetch_rows(DATES_QUERY, period.start_key, period.end_key, opener=connect)
        firsts = [r["first_date_key"] for r in rows if r.get("first_date_key")]
        lasts = [r["last_date_key"] for r in rows if r.get("last_date_key")]
        note = coverage_note(period, min(firsts, default=None), max(lasts, default=None))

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
    result = {
        "period": period.label,
        "scope": "flights between the 30 busiest US airports; weather at the departure "
        "airport in the scheduled departure hour",
        "baseline": BASELINE,
        "conditions": conditions,
    }
    if period.whole_months:
        result["months"] = sorted({m for g in combined.values() for m in g["months"]})
    if note and conditions:
        result["data_note"] = note
    return result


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
