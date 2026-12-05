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
