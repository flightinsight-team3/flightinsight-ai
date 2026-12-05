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
    ]  # fmt: skip
    nonstop, hubs, connect = graph_checks(docs)
    assert nonstop.expected[0] == "3|all:LAS,MIA,PHX" and nonstop.expected[1].startswith("PHX|")
    assert hubs.expected == ["DEN|Denver|Denver"]
    assert connect.expected[1].startswith("PHX|")
    assert "70.0% on time" in connect.note and "72.0% both legs" in connect.note


def test_sql_checks_use_the_rows():
    from check_accuracy import FLIGHT_SQL, sql_checks

    def fetch(query, *params):
        if query == FLIGHT_SQL:
            return [{"origin": "SLC", "dest": "MIA", "dep_delay_min": 106,
                     "arr_delay_min": 86}] if params[1] == "172" else []  # fmt: skip
        return [
            {"condition": "Snow", "completed": 10, "on_time": 4, "arr_delay_total": 600},
            {"condition": "Clear", "completed": 100, "on_time": 80, "arr_delay_total": 700},
        ]

    flight, missing, snow = sql_checks(fetch)
    assert flight.expected[2:] == ["86"] and flight.expected[0].startswith("SLC|")
    assert found(missing.expected[0], "AA 100 is not in the loaded data.")
    assert snow.expected == ["53.0"] and "snow 60.0 min, clear 7.0 min" in snow.note
