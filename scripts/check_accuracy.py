"""Accuracy check: ask the agent 22 questions and compare its numbers with answers computed
straight from the data with separate, simple arithmetic, not with the agent's tools:
route statistics and the route network from the Cosmos documents, flight lookup, weather and
questions about a few days (January 5-10) from Azure SQL tables.

    python scripts/check_accuracy.py                       # default Gemini model
    python scripts/check_accuracy.py --provider ollama
    python scripts/check_accuracy.py --out data/accuracy_check.md

A question passes when every expected number (or name) appears in the answer; numbers may be
rounded to one decimal. Uses real Cosmos data, Azure SQL, Ollama (for the safety search) and
LLM quota. SQL or graph questions are left out when that source is not configured.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functions"))

NEW_YORK = ("EWR", "JFK", "LGA")
MIN_FLIGHTS = 100  # same minimum as get_delay_breakdown
RETRY_SECONDS = 20  # Gemini sometimes returns 503 (high demand) for a while
GRAPH_MONTHS = (202401, 202402)  # the months the route network graph covers
GRAPH_DAYS = 31 + 29  # days in those months
MIN_LEG_FLIGHTS = 5  # a one-stop leg needs one flight a day on average, and at least this many
NOT_FOUND = ("not found|no record|couldn't find|could not find|no data|not in the|"
             "doesn't appear|does not appear|isn't in|is not in|no flight")  # fmt: skip


@dataclass
class Check:
    question: str
    expected: list[str]  # what the question asks: numbers ("79.56") or names ("Envoy");
    # "MIA|Miami" accepts either spelling; "all:ATL,BOS" needs every item
    follow_up: bool = False  # asked right after the previous question, in the same chat
    needs_citation: bool = False
    note: str = ""
    answer: str = ""
    seconds: float = 0.0
    missing: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.missing


# ── ground truth from Cosmos ─────────────────────────────────────────────────────────────


def completed_flights(stats: dict) -> int:
    """Documents synced from vw_route_summary have no completed_flights: derive it."""
    if stats.get("completed_flights") is not None:
        return stats["completed_flights"]
    return stats["flights"] - (stats.get("cancelled") or 0) - (stats.get("diverted") or 0)


def weighted(items: list[dict]) -> dict:
    """Flights, on-time %, average arrival delay and cancel % of several stats blocks."""
    flights = sum(i["flights"] for i in items)
    completed = sum(completed_flights(i) for i in items)
    on_time = sum(i["on_time_rate"] * completed_flights(i) for i in items
                  if i["on_time_rate"] is not None)  # fmt: skip
    delay = sum(i["avg_arr_delay_min"] * completed_flights(i) for i in items
                if i["avg_arr_delay_min"] is not None)  # fmt: skip
    return {
        "flights": flights,
        "on_time_pct": round(on_time / completed * 100, 2),
        "delay_min": round(delay / completed, 1),
        "cancel_pct": round(sum(i.get("cancelled", 0) for i in items) / flights * 100, 2),
    }


def rank(docs: list[dict], month: int, by: str) -> list[tuple[str, dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for doc in docs:
        if doc["month_key"] != month:
            continue
        if by == "airline":
            for row in doc["by_airline"]:
                groups[row["carrier_code"]].append(row)
        else:
            groups[doc[by]].append(doc["totals"])
    rows = [(key, weighted(items)) for key, items in groups.items()]
    return [(key, stats) for key, stats in rows if stats["flights"] >= MIN_FLIGHTS]


def build_checks(docs: list[dict]) -> list[Check]:
    from app.names import AIRPORTS, airline_name

    def route(origins, dests, month):
        return weighted([d["totals"] for d in docs if d["origin"] in origins
                         and d["dest"] in dests and d["month_key"] == month])  # fmt: skip

    sea_jan, sea_feb = route(["SEA"], NEW_YORK, 202401), route(["SEA"], NEW_YORK, 202402)
    atl_jan = route(["ATL"], ["ORD"], 202401)
    atl_ord = next(d for d in docs if d["id"] == "ATL-ORD-202401")
    best_atl = max(atl_ord["by_airline"], key=lambda r: r["on_time_rate"] or 0)
    worst_airline, wa = max(rank(docs, 202401, "airline"), key=lambda r: r[1]["delay_min"])
    worst_origin, wo = max(rank(docs, 202402, "origin"), key=lambda r: r[1]["delay_min"])
    best_origin, bo = max(rank(docs, 202402, "origin"), key=lambda r: r[1]["on_time_pct"])
    cancel_airline, ca = max(rank(docs, 202401, "airline"), key=lambda r: r[1]["cancel_pct"])
    worst_dest, wd = max(rank(docs, 202401, "dest"), key=lambda r: r[1]["delay_min"])

    def airport(code: str) -> str:
        city, name = AIRPORTS[code]
        return f"{code}|{city}|{name}"

    def first_word(code: str) -> str:
        return airline_name(code).split()[0]

    return [
        Check("How on time were Seattle to New York flights in January 2024?",
              [f"{sea_jan['on_time_pct']}"], note="City name → EWR, JFK, LGA; combined total"),
        Check("What about February?", [f"{sea_feb['on_time_pct']}"], follow_up=True,
              note="Follow-up keeps the route"),
        Check("How on time was ATL to ORD in January 2024?",
              [f"{atl_jan['on_time_pct']}"]),
        Check("Which airline had the best on-time rate from ATL to ORD in January 2024?",
              [first_word(best_atl["carrier_code"]),
               f"{round(best_atl['on_time_rate'] * 100, 2)}"]),
        Check("Which airline had the longest average arrival delays in January 2024?",
              [first_word(worst_airline), f"{wa['delay_min']}"]),
        Check("Which airline cancelled the largest share of its flights in January 2024?",
              [first_word(cancel_airline), f"{ca['cancel_pct']}"]),
        Check("Which departure airport was the worst for delays in February 2024?",
              [airport(worst_origin), f"{wo['delay_min']}"]),
        Check("Which departure airport had the best on-time rate in February 2024?",
              [airport(best_origin), f"{bo['on_time_pct']}"]),
        Check("Which arrival airport had the longest average arrival delays in January 2024?",
              [airport(worst_dest), f"{wd['delay_min']}"]),
        Check("What risks do pilots report when flights are delayed?", [], needs_citation=True,
              note="Must cite at least one ASRS report from the search results"),
    ]  # fmt: skip


# ── route network (graph) ground truth from the same Cosmos documents ────────────────────


def on_time(items: list[dict]) -> float:
    """On-time fraction of several stats blocks, weighted by completed flights."""
    completed = sum(completed_flights(i) for i in items)
    return sum(i["on_time_rate"] * completed_flights(i) for i in items) / completed


def best_connection(legs: dict, origins, dests, days: int) -> dict:
    """The best one-stop path, ranked the way the route network tool promises: highest chance
    both legs are on time, legs with fewer than one flight a day (at least MIN_LEG_FLIGHTS)
    left out. legs: {(origin, dest): (flights, on-time fraction)}."""
    least = max(MIN_LEG_FLIGHTS, days)
    best = None
    for (origin, via), (flights1, rate1) in legs.items():
        if origin not in origins or via in origins or via in dests or rate1 is None:
            continue
        for dest in dests:
            flights2, rate2 = legs.get((via, dest), (0, None))
            if rate2 is None or min(flights1, flights2) < least:
                continue
            key = (rate1 * rate2, min(flights1, flights2))
            if best is None or key > best["key"]:
                best = {"key": key, "via": via, "rates": (rate1, rate2), "both": rate1 * rate2}
    return best


def graph_checks(docs: list[dict]) -> list[Check]:
    """Nonstop, hub and one-stop questions. The graph has one edge per airport pair for the
    months it covers, so the documents of those months are added up per pair."""
    from app.names import AIRPORTS

    pairs: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for doc in docs:
        if doc["month_key"] in GRAPH_MONTHS:
            pairs[(doc["origin"], doc["dest"])].append(doc["totals"])

    def airport(code: str) -> str:
        city, name = AIRPORTS[code]
        return f"{code}|{city}|{name}"

    den = {dest: sum(t["flights"] for t in items)
           for (origin, dest), items in pairs.items() if origin == "DEN"}  # fmt: skip
    departures: dict[str, int] = defaultdict(int)
    destinations: dict[str, int] = defaultdict(int)
    for (origin, _), items in pairs.items():
        departures[origin] += sum(t["flights"] for t in items)
        destinations[origin] += 1
    hub = max(departures, key=lambda a: (destinations[a], departures[a]))
    direct = round(on_time(pairs[("SEA", "MIA")]) * 100, 2)
    legs = {pair: (sum(t["flights"] for t in items), on_time(items))
            for pair, items in pairs.items()}  # fmt: skip
    best = best_connection(legs, ["SEA"], ["MIA"], GRAPH_DAYS)

    feb = defaultdict(list)
    for doc in docs:
        if doc["month_key"] == 202402:
            feb[(doc["origin"], doc["dest"])].append(doc["totals"])
    feb_nyc = on_time([t for (o, d), items in feb.items() if o == "SEA" and d in NEW_YORK
                       for t in items])  # fmt: skip
    feb_legs = {pair: (sum(t["flights"] for t in items), on_time(items))
                for pair, items in feb.items()}  # fmt: skip
    feb_best = best_connection(feb_legs, ["SEA"], NEW_YORK, 29)

    return [
        Check("Where can I fly nonstop from Denver?",
              [f"{len(den)}|all:{','.join(sorted(den))}", airport(max(den, key=den.get))],
              note="Graph: the number of destinations (or all of them listed) and the "
                   "busiest one"),
        Check("Which airports are the biggest hubs?", [airport(hub)],
              note="Graph: most nonstop destinations, then departures"),
        Check("How do I connect from Seattle to Miami?",
              ["direct|nonstop|non-stop", airport(best["via"])],
              note=f"Graph: says there is a nonstop ({direct}% on time) and names the best "
                   f"one-stop airport ({round(best['both'] * 100, 2)}% both legs on time)"),
        Check("Was Seattle to New York on time in February 2024, and is there a better "
              "connection?",
              [f"{round(feb_nyc * 100, 2)}", airport(feb_best["via"]),
               *(f"{round(r * 100, 2)}" for r in feb_best["rates"])],
              note="Graph: February on-time rate, the best one-stop airport (no rare legs) "
                   "and each leg's on-time rate"),
    ]  # fmt: skip


# ── flight lookup and weather ground truth from Azure SQL tables ─────────────────────────

FLIGHT_SQL = """
SELECT o.iata_code AS origin, d.iata_code AS dest, f.dep_delay_min, f.arr_delay_min,
       f.sched_dep_local
FROM dbo.fact_flights AS f
JOIN dbo.dim_airlines AS a ON a.airline_key = f.airline_key
JOIN dbo.dim_routes AS r ON r.route_key = f.route_key
JOIN dbo.dim_airports AS o ON o.airport_key = r.origin_airport_key
JOIN dbo.dim_airports AS d ON d.airport_key = r.dest_airport_key
WHERE a.carrier_code = ? AND f.flight_number = ? AND f.date_key = ?
"""

# Row by row from vw_flights, using the weather rule documented in vw_weather_impact, to check
# the view's sums and the tool's comparison with clear weather.
WEATHER_SQL = """
SELECT CASE
           WHEN origin_is_adverse IS NULL THEN 'No observation'
           WHEN origin_present_weather LIKE '%SN%' THEN 'Snow'
           WHEN origin_present_weather LIKE '%TS%' THEN 'Thunderstorm'
           WHEN origin_present_weather LIKE '%FG%' OR origin_visibility_mi < 1 THEN 'Fog'
           WHEN origin_present_weather LIKE '%RA%' OR origin_present_weather LIKE '%DZ%'
               THEN 'Rain'
           WHEN origin_wind_speed_mph >= 25 OR origin_wind_gust_mph >= 35 THEN 'High wind'
           ELSE 'Clear'
       END AS condition,
       SUM(is_completed) AS completed, SUM(is_on_time) AS on_time,
       SUM(CASE WHEN is_completed = 1 THEN arr_delay_min END) AS arr_delay_total
FROM dbo.vw_flights
WHERE date_key >= ? AND date_key <= ?
GROUP BY CASE
           WHEN origin_is_adverse IS NULL THEN 'No observation'
           WHEN origin_present_weather LIKE '%SN%' THEN 'Snow'
           WHEN origin_present_weather LIKE '%TS%' THEN 'Thunderstorm'
           WHEN origin_present_weather LIKE '%FG%' OR origin_visibility_mi < 1 THEN 'Fog'
           WHEN origin_present_weather LIKE '%RA%' OR origin_present_weather LIKE '%DZ%'
               THEN 'Rain'
           WHEN origin_wind_speed_mph >= 25 OR origin_wind_gust_mph >= 35 THEN 'High wind'
           ELSE 'Clear'
       END
"""


def sql_checks(fetch) -> list[Check]:
    """fetch(query, *params) -> rows as dicts (app.sql.fetch_rows)."""
    from app.names import AIRPORTS

    def airport(code: str) -> str:
        city, name = AIRPORTS[code]
        return f"{code}|{city}|{name}"

    checks = []
    legs = fetch(FLIGHT_SQL, "AA", "172", 20240115)
    if len(legs) == 1:
        leg = legs[0]
        checks.append(Check("Was AA 172 late on January 15, 2024? Why?",
                            [airport(leg["origin"]), airport(leg["dest"]),
                             f"{leg['arr_delay_min']}"],
                            note="Flight lookup: route and arrival delay"))  # fmt: skip
        # Local time without any time zone code: BTS's local schedule plus the delay.
        left = datetime.fromisoformat(str(leg["sched_dep_local"])) + timedelta(
            minutes=leg["dep_delay_min"]
        )
        city = AIRPORTS[leg["origin"]][0]
        checks.append(
            Check(
                f"What time did AA 172 actually leave {city} on January 15, 2024, local time?",
                [f"{left.hour % 12 or 12}:{left.minute:02d}"],
                note="Local time, never UTC (BTS schedule plus departure delay)",
            )
        )
    if not fetch(FLIGHT_SQL, "AA", "100", 20240115):
        checks.append(Check("Was AA 100 late on January 15, 2024?", [NOT_FOUND],
                            note="Not in the data: must say so"))  # fmt: skip

    weather = {row["condition"]: row for row in fetch(WEATHER_SQL, 20240101, 20240131)}
    snow, clear = weather["Snow"], weather["Clear"]

    def delay(row: dict) -> float:
        return round(row["arr_delay_total"] / row["completed"], 1)

    checks.append(Check("How much longer are delays on snowy days in January 2024?",
                        [f"{round(delay(snow) - delay(clear), 1)}"],
                        note=f"Weather: extra delay vs clear (snow {delay(snow)} min, clear "
                             f"{delay(clear)} min)"))  # fmt: skip
    return checks


# ── questions about a few days, from the flight rows in Azure SQL ───────────────────────

# From the fact and dimension tables (not vw_flights, which the tools use). Completed = not
# cancelled, not diverted, arrival delay known; on time = completed and under 15 minutes late.
DAYS_SQL = """
SELECT o.iata_code AS origin, d.iata_code AS dest, a.carrier_code, COUNT(*) AS flights,
       SUM(CASE WHEN f.is_cancelled = 0 AND f.is_diverted = 0 AND f.arr_delay_min IS NOT NULL
                THEN 1 ELSE 0 END) AS completed,
       SUM(CASE WHEN f.is_cancelled = 0 AND f.is_diverted = 0 AND f.arr_delay_min < 15
                THEN 1 ELSE 0 END) AS on_time,
       SUM(CASE WHEN f.is_cancelled = 0 AND f.is_diverted = 0 THEN f.arr_delay_min END)
           AS delay_total
FROM dbo.fact_flights AS f
JOIN dbo.dim_airlines AS a ON a.airline_key = f.airline_key
JOIN dbo.dim_routes AS r ON r.route_key = f.route_key
JOIN dbo.dim_airports AS o ON o.airport_key = r.origin_airport_key
JOIN dbo.dim_airports AS d ON d.airport_key = r.dest_airport_key
WHERE f.date_key >= ? AND f.date_key <= ?
GROUP BY o.iata_code, d.iata_code, a.carrier_code
"""


def add_rows(rows: list[dict]) -> dict:
    """flights, completed, on_time and delay_total added up."""
    keys = ("flights", "completed", "on_time", "delay_total")
    return {k: sum(r[k] or 0 for r in rows) for k in keys}


def day_checks(fetch, docs: list[dict], with_graph: bool) -> list[Check]:
    """Five questions about a few days. The graph's routes are the airport pairs of the route
    documents (the graph is built from the same months)."""
    from app.names import AIRPORTS, airline_name

    def airport(code: str) -> str:
        city, name = AIRPORTS[code]
        return f"{code}|{city}|{name}"

    def pairs(rows):
        grouped = defaultdict(list)
        for r in rows:
            grouped[(r["origin"], r["dest"])].append(r)
        return {pair: add_rows(items) for pair, items in grouped.items()}

    def rate(t):
        return t["on_time"] / t["completed"]

    graph = {(d["origin"], d["dest"]) for d in docs}
    jan5 = fetch(DAYS_SQL, 20240105, 20240110)
    sea_nyc = add_rows([r for r in jan5 if r["origin"] == "SEA" and r["dest"] in NEW_YORK])
    checks = [Check("How on time were Seattle to New York flights from January 5 to 10, 2024?",
                    [f"{round(rate(sea_nyc) * 100, 2)}"],
                    note="Days: combined on-time rate of the New York airports")]  # fmt: skip

    by_airline = defaultdict(list)
    for r in fetch(DAYS_SQL, 20240115, 20240121):
        by_airline[r["carrier_code"]].append(r)
    airlines = {code: add_rows(rows) for code, rows in by_airline.items()}
    airlines = {c: t for c, t in airlines.items() if t["flights"] >= MIN_FLIGHTS}
    worst = max(airlines, key=lambda c: airlines[c]["delay_total"] / airlines[c]["completed"])
    delay = round(airlines[worst]["delay_total"] / airlines[worst]["completed"], 1)
    checks.append(
        Check(
            "Which airline had the longest average arrival delays from January 15 to 21, 2024?",
            [airline_name(worst).split()[0], f"{delay}"],
            note="Days: airline and minutes",
        )
    )

    weather = {row["condition"]: row for row in fetch(WEATHER_SQL, 20240108, 20240114)}
    snow, clear = weather["Snow"], weather["Clear"]
    extra = round(round(snow["arr_delay_total"] / snow["completed"], 1)
                  - round(clear["arr_delay_total"] / clear["completed"], 1), 1)  # fmt: skip
    checks.append(Check("How much longer were delays on snowy days from January 8 to 14, 2024?",
                        [f"{extra}"], note="Days: extra delay vs clear weather"))  # fmt: skip
    if not with_graph:
        return checks

    days = {pair: (t["flights"], rate(t) if t["completed"] else None)
            for pair, t in pairs(jan5).items() if pair in graph and t["flights"]}  # fmt: skip
    best = best_connection(days, ["SEA"], ["MIA"], 6)
    checks.append(Check("How do I connect from Seattle to Miami between January 5 and 10, 2024?",
                        ["direct|nonstop|non-stop", airport(best["via"])],
                        note=f"Days: best one-stop airport ({round(best['both'] * 100, 2)}% "
                             "both legs on time)"))  # fmt: skip

    feb = {pair: t for pair, t in pairs(fetch(DAYS_SQL, 20240201, 20240207)).items()
           if pair in graph and pair[0] == "DEN" and t["flights"]}  # fmt: skip
    busiest = max(feb, key=lambda p: feb[p]["flights"])[1]
    dests = ",".join(sorted(d for _, d in feb))
    checks.append(
        Check(
            "Where could I fly nonstop from Denver between February 1 and 7, 2024?",
            [f"{len(feb)}|all:{dests}", airport(busiest)],
            note="Days: number of destinations (or all listed) and the busiest",
        )
    )
    return checks


# ── comparing ────────────────────────────────────────────────────────────────────────────


def found(expected: str, text: str) -> bool:
    """The value appears in the text, also when rounded to one decimal (79.56 → 79.6)."""
    if "|" in expected:
        return any(found(option, text) for option in expected.split("|"))
    if expected.startswith("all:"):
        return all(found(item, text) for item in expected[4:].split(","))
    if not re.fullmatch(r"-?\d+(\.\d+)?", expected):
        return expected.casefold() in text.casefold()
    value = float(expected)
    numbers = {float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", text.replace(",", ""))}
    return any(abs(n - value) < 1e-9 or abs(n - round(value, 1)) < 1e-9 for n in numbers)


def run(checks: list[Check], agent) -> None:
    from app.agent.agent import ask, cited_reports

    history = []
    for check in checks:
        answer = None
        for attempt in (1, 2):
            try:
                answer = ask(agent, check.question, history if check.follow_up else [])
                break
            except Exception as e:  # LLM overloaded: wait once, then record the failure
                print(f"  attempt {attempt} failed: {type(e).__name__}: {str(e)[:80]}")
                if attempt == 1:
                    time.sleep(RETRY_SECONDS)
        if answer is None:
            check.missing = ["an answer (the LLM failed twice)"]
            print(f"  ---  FAIL (no answer)  {check.question}")
            continue
        history = answer.messages
        check.answer, check.seconds = answer.text, answer.seconds
        check.missing = [e for e in check.expected if not found(e, answer.text)]
        if check.needs_citation and not cited_reports(answer):
            check.missing.append("an ASRS citation")
        mark = "pass" if check.passed else f"FAIL (missing {', '.join(check.missing)})"
        print(f"{check.seconds:5.1f}s  {mark}  {check.question}")


def report(checks: list[Check], model: str) -> str:
    passed = sum(c.passed for c in checks)
    lines = [
        "# Accuracy check",
        "",
        f"Model: `{model}`. Expected values are computed straight from the Cosmos documents "
        "and Azure SQL tables. "
        f"**{passed} of {len(checks)} answers** contain every expected value.",
        "",
        "| # | Question | Expected | Result | Time (s) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for i, c in enumerate(checks, 1):
        expected = ", ".join(c.expected) or c.note
        result = "pass" if c.passed else f"missing {', '.join(c.missing)}"
        lines.append(f"| {i} | {c.question} | {expected} | {result} | {c.seconds:.1f} |")
    lines += ["", "## Answers", ""]
    for i, c in enumerate(checks, 1):
        lines += [f"**{i}. {c.question}**", "", c.answer.strip(), ""]
    return "\n".join(lines)


def extra_checks(docs: list[dict]) -> list[Check]:
    """Graph and SQL questions, when those sources are configured."""
    from app.sql import fetch_rows, sql_settings
    from app.tools.route_network import gremlin_settings

    extra = []
    if gremlin_settings() is None:
        print("Route network graph not configured: skipping the graph questions")
    else:
        extra += graph_checks(docs)
    if sql_settings() is None:
        print("Azure SQL not configured: skipping the flight, weather and date questions")
    else:
        extra += sql_checks(fetch_rows)
        extra += day_checks(fetch_rows, docs, with_graph=gremlin_settings() is not None)
    return extra


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", default="gemini", choices=["gemini", "ollama"])
    parser.add_argument("--model", default=None)
    parser.add_argument("--out", default="data/accuracy_check.md")
    args = parser.parse_args(argv)

    from app.agent.agent import build_agent
    from app.agent.llm import default_model
    from app.asrs.store import route_container

    query = "SELECT c.id, c.origin, c.dest, c.month_key, c.totals, c.by_airline FROM c"
    docs = list(route_container().query_items(query, enable_cross_partition_query=True))
    checks = build_checks(docs)
    checks[-1:-1] = extra_checks(docs)  # keep the safety question last
    model = args.model or default_model(args.provider)
    run(checks, build_agent(args.provider, model))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report(checks, model), encoding="utf-8")
    print(f"\n{sum(c.passed for c in checks)} of {len(checks)} passed. Wrote {out}")


if __name__ == "__main__":
    main()
