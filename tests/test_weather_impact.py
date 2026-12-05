"""get_weather_impact: months combined by flights and compared with clear weather.
Fake connection, no network."""

from decimal import Decimal

import pytest

from app.tools.weather_impact import QUERY, get_weather_impact

COLUMNS = ("month_key", "origin_condition", "flights", "cancel_rate", "on_time_rate",
           "avg_dep_delay_min", "avg_arr_delay_min")  # fmt: skip
ROWS = [
    (202401, "Clear / other", 9000, Decimal("0.0100"), Decimal("0.8000"), Decimal("8.00"),
     Decimal("5.00")),
    (202402, "Clear / other", 1000, Decimal("0.0000"), Decimal("0.9000"), Decimal("3.00"),
     Decimal("0.00")),
    (202401, "Snow", 500, Decimal("0.1000"), Decimal("0.5000"), Decimal("30.00"),
     Decimal("35.00")),
    (202401, "No observation", 100, Decimal("0.0200"), None, None, None),
]  # fmt: skip


class FakeConnection:
    def __init__(self):
        self.executed = []
        self.description = [(name,) for name in COLUMNS]

    def cursor(self):
        return self

    def execute(self, query, *params):
        self.executed.append((query, params))

    def fetchall(self):
        return ROWS

    def close(self):
        pass


def impact(*args):
    connection = FakeConnection()
    return get_weather_impact(*args, connect=lambda: connection), connection


def test_query_uses_month_parameters():
    _, connection = impact("2024-01", 202402)
    assert connection.executed == [(QUERY, (202401, 202402))]


def test_months_are_combined_by_flights_and_compared_with_clear():
    result, _ = impact(202401, 202402)

    snow, clear, no_obs = result["conditions"]  # worst average arrival delay first
    assert clear["condition"] == "Clear / other" and clear["flights"] == 10000
    assert clear["on_time_rate"] == round((9000 * 0.8 + 1000 * 0.9) / 10000, 4)
    assert clear["avg_arr_delay_min"] == 4.5
    assert snow["condition"] == "Snow"
    assert snow["extra_arr_delay_min_vs_clear"] == 30.5
    assert snow["on_time_rate_change_vs_clear"] == round(0.5 - 0.81, 4)
    assert snow["cancel_rate_change_vs_clear"] == 0.091
    assert no_obs["avg_arr_delay_min"] is None
    assert "extra_arr_delay_min_vs_clear" not in no_obs
    assert result["months"] == [202401, 202402] and result["baseline"] == "Clear / other"


@pytest.mark.parametrize(
    "args,message", [(("January",), "start must be"), ((202403, 202401), "after")]
)
def test_bad_months_never_connect(args, message):
    def connect():
        raise AssertionError("connected")

    with pytest.raises(ValueError, match=message):
        get_weather_impact(*args, connect=connect)
