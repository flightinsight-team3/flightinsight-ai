"""The accuracy script's matching and arithmetic. No network."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from check_accuracy import found, weighted  # noqa: E402


def test_found_accepts_rounding_and_names():
    text = "Envoy Air had an on-time rate of 79.6% and 1,986 flights, 17.6 minutes late."
    assert found("79.56", text) and found("17.6", text) and found("1986", text)
    assert found("envoy", text)
    assert not found("79.5", text) and not found("Delta", text)
    assert found("DFW|Dallas-Fort Worth|Dallas/Fort Worth", "Dallas/Fort Worth had 21.1 min")
    assert found("3|all:LAS,PHX", "Phoenix (PHX) and Las Vegas (LAS)")
    assert found("3|all:LAS,PHX", "3 destinations") and not found("3|all:LAS,PHX", "PHX only")


def test_weighted_uses_completed_flights():
    stats = weighted([
        {"flights": 100, "completed_flights": 90, "cancelled": 10, "on_time_rate": 0.8,
         "avg_arr_delay_min": 10.0},
        {"flights": 10, "completed_flights": 10, "cancelled": 0, "on_time_rate": 0.5,
         "avg_arr_delay_min": 40.0},
    ])  # fmt: skip
    assert stats == {"flights": 110, "on_time_pct": 77.0, "delay_min": 13.0, "cancel_pct": 9.09}


def test_weighted_derives_completed_flights():
    stats = weighted([{"flights": 100, "cancelled": 5, "diverted": 5, "on_time_rate": 0.8,
                       "avg_arr_delay_min": 10.0}])  # fmt: skip
    assert stats == {"flights": 100, "on_time_pct": 80.0, "delay_min": 10.0, "cancel_pct": 5.0}


def _doc(origin, dest, month, flights, on_time_rate):
    return {"origin": origin, "dest": dest, "month_key": month,
            "totals": {"flights": flights, "completed_flights": flights, "cancelled": 0,
                       "on_time_rate": on_time_rate, "avg_arr_delay_min": 5.0}}  # fmt: skip


def test_graph_checks_add_up_both_months():
    from check_accuracy import graph_checks

    docs = [
        _doc("DEN", "PHX", 202401, 100, 0.8), _doc("DEN", "PHX", 202402, 100, 0.6),
        _doc("DEN", "LAS", 202401, 150, 0.9), _doc("DEN", "LAS", 202403, 999, 0.9),
        _doc("SEA", "MIA", 202401, 50, 0.7), _doc("SEA", "PHX", 202401, 100, 0.9),
        _doc("PHX", "MIA", 202401, 100, 0.8), _doc("SEA", "DEN", 202401, 100, 0.5),
        _doc("DEN", "MIA", 202401, 100, 0.9),
        # SEA→LAX→MIA has the best chance, but LAX→MIA flew 3 times in two months: too rare.
        _doc("SEA", "LAX", 202401, 100, 1.0), _doc("LAX", "MIA", 202401, 3, 1.0),
        # February: SEA→PHX→EWR beats SEA→ORD→JFK, whose second leg is too rare (20 < 29).
        _doc("SEA", "EWR", 202402, 80, 0.75), _doc("SEA", "JFK", 202402, 20, 0.5),
        _doc("SEA", "PHX", 202402, 100, 0.9), _doc("PHX", "EWR", 202402, 40, 0.85),
        _doc("SEA", "ORD", 202402, 100, 0.95), _doc("ORD", "JFK", 202402, 20, 1.0),
    ]  # fmt: skip
    nonstop, hubs, connect, february = graph_checks(docs)
    assert nonstop.expected[0] == "3|all:LAS,MIA,PHX" and nonstop.expected[1].startswith("PHX|")
    assert hubs.expected[0].startswith("SEA|")  # 7 nonstop destinations
    assert connect.expected[1].startswith("PHX|")
    assert "70.0% on time" in connect.note and "72.0% both legs" in connect.note
    rate, via, *legs = february.expected
    assert rate == "70.0"  # (80 * 0.75 + 20 * 0.5) / 100
    assert via.startswith("PHX|") and legs == ["90.0", "85.0"]


def test_sql_checks_use_the_rows():
    from check_accuracy import FLIGHT_SQL, sql_checks

    def fetch(query, *params):
        if query == FLIGHT_SQL:
            leg = {"origin": "SLC", "dest": "MIA", "dep_delay_min": 106, "arr_delay_min": 86,
                   "sched_dep_local": "2024-01-15T07:59:00"}  # fmt: skip
            return [leg] if params[1] == "172" else []
        return [
            {"condition": "Snow", "completed": 10, "on_time": 4, "arr_delay_total": 600},
            {"condition": "Clear", "completed": 100, "on_time": 80, "arr_delay_total": 700},
        ]

    flight, local, missing, snow = sql_checks(fetch)
    assert local.expected == ["9:45"] and "leave Salt Lake City" in local.question
    assert flight.expected[2:] == ["86"] and flight.expected[0].startswith("SLC|")
    assert found(missing.expected[0], "AA 100 is not in the loaded data.")
    assert snow.expected == ["53.0"] and "snow 60.0 min, clear 7.0 min" in snow.note


def test_day_checks_use_the_rows():
    from check_accuracy import DAYS_SQL, day_checks

    def row(o, d, carrier, flights, completed, on_time, delay_total):
        return {"origin": o, "dest": d, "carrier_code": carrier, "flights": flights,
                "completed": completed, "on_time": on_time, "delay_total": delay_total}  # fmt: skip

    days = {
        20240105: [row("SEA", "JFK", "DL", 10, 10, 6, 100), row("SEA", "EWR", "UA", 10, 10, 8, 50),
                   row("SEA", "MIA", "AS", 5, 4, 1, 120), row("SEA", "PHX", "AA", 10, 10, 9, 0),
                   row("PHX", "MIA", "AA", 10, 10, 5, 0), row("SEA", "DEN", "UA", 10, 10, 10, 0),
                   row("DEN", "MIA", "UA", 10, 10, 4, 0)],
        20240115: [row("SEA", "JFK", "B6", 200, 100, 50, 3000),
                   row("SEA", "JFK", "DL", 300, 300, 270, 600),
                   row("SEA", "JFK", "OO", 50, 50, 0, 5000)],  # too few flights to rank
        20240201: [row("DEN", "PHX", "WN", 30, 30, 20, 0), row("DEN", "LAS", "WN", 20, 20, 10, 0),
                   row("DEN", "XXX", "WN", 99, 99, 99, 0)],  # not a graph route
    }  # fmt: skip
    weather = [{"condition": "Snow", "completed": 10, "arr_delay_total": 600},
               {"condition": "Clear", "completed": 100, "arr_delay_total": 700}]  # fmt: skip

    def fetch(query, start, end):
        return days[start] if query == DAYS_SQL else weather

    docs = [{"origin": o, "dest": d} for o, d in (("SEA", "MIA"), ("SEA", "PHX"), ("PHX", "MIA"),
            ("SEA", "DEN"), ("DEN", "MIA"), ("DEN", "PHX"), ("DEN", "LAS"))]  # fmt: skip
    route, airline, snow, connect, nonstop = day_checks(fetch, docs, with_graph=True)
    assert route.expected == ["70.0"]  # SEA to JFK and EWR together: 14 of 20
    assert airline.expected == ["JetBlue", "30.0"]
    assert snow.expected == ["53.0"]
    assert connect.expected[1].startswith("PHX|")  # 0.9 * 0.5 beats 1.0 * 0.4
    assert nonstop.expected == ["2|all:LAS,PHX", "PHX|Phoenix|Phoenix Sky Harbor"]
    assert len(day_checks(fetch, docs, with_graph=False)) == 3
