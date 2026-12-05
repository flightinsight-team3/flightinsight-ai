"""lookup_flight argument checks and row shaping, and the SQL settings, with a fake connection.
No network, no ODBC driver."""

import struct
from datetime import date, datetime, time
from decimal import Decimal

import pytest

from app import sql
from app.tools.flight_lookup import (
    airline_code,
    flight,
    lookup_flight,
    parse_date,
    weather_category,
)

ROW = {
    "flight_id": 1, "full_date": date(2024, 1, 15), "carrier_code": "AA",
    "airline_name": "American Airlines", "flight_number": "100", "origin": "JFK",
    "origin_city": "New York", "dest": "LAX", "dest_city": "Los Angeles",
    "sched_dep_local": time(8, 0), "sched_dep_utc": datetime(2024, 1, 15, 13, 0),
    "actual_dep_utc": datetime(2024, 1, 15, 13, 42), "sched_arr_utc": datetime(2024, 1, 15, 19, 30),
    "actual_arr_utc": datetime(2024, 1, 15, 20, 5), "dep_delay_min": 42, "arr_delay_min": 35,
    "status": "Delayed", "cancellation_reason": None, "carrier_delay_min": 20,
    "weather_delay_min": None, "nas_delay_min": 15, "security_delay_min": None,
    "late_aircraft_delay_min": None, "origin_temperature_f": Decimal("28.4"),
    "origin_wind_speed_mph": Decimal("17.0"), "origin_visibility_mi": Decimal("2.5"),
    "origin_present_weather": "-SN", "dest_temperature_f": Decimal("61.0"),
    "dest_wind_speed_mph": Decimal("5.0"), "dest_visibility_mi": Decimal("10.0"),
    "dest_present_weather": None,
}  # fmt: skip


class FakeConnection:
    def __init__(self, rows):
        self.rows, self.executed, self.closed = rows, [], False

    def cursor(self):
        return self

    def execute(self, query, *params):
        self.executed.append((query, params))
        self.description = [(name,) for name in (self.rows[0] if self.rows else ROW)]

    def fetchall(self):
        return [tuple(row.values()) for row in self.rows]

    def close(self):
        self.closed = True


def run(rows, *args):
    connection = FakeConnection(rows)
    return lookup_flight(*args, connect=lambda: connection), connection


def test_runs_the_function_with_parameters_and_groups_the_row():
    result, connection = run([ROW], "American", "AA 0100", "2024-01-15")

    [(query, params)] = connection.executed
    assert query == "SELECT * FROM dbo.fn_flight_status(?, ?, ?)"
    assert params == ("AA", "100", date(2024, 1, 15))
    assert connection.closed
    assert result["airline"] == "AA" and result["flight_number"] == "100"
    assert result["date"] == "2024-01-15"
    [leg] = result["legs"]
    assert leg["status"] == "Delayed" and leg["arrival_delay_min"] == 35
    assert leg["local_times"] == {  # JFK departures in EST, LAX arrivals in PST
        "scheduled_departure": "2024-01-15 8:00 AM EST",
        "actual_departure": "2024-01-15 8:42 AM EST",
        "scheduled_arrival": "2024-01-15 11:30 AM PST",
        "actual_arrival": "2024-01-15 12:05 PM PST",
    }
    assert "times_utc" not in leg
    assert leg["delay_causes_min"] == {"airline": 20, "air_traffic_system": 15}
    assert leg["weather"]["origin"] == {"temperature_f": 28.4, "wind_speed_mph": 17.0,
                                        "visibility_mi": 2.5, "conditions": "-SN",
                                        "category": "Snow"}  # fmt: skip
    assert "cancellation_reason" not in leg


def test_legs_are_in_departure_order_and_cancellations_keep_their_reason():
    second = {**ROW, "origin": "LAX", "dest": "HNL", "sched_dep_utc": datetime(2024, 1, 15, 21)}
    cancelled = {**ROW, "status": "Cancelled", "cancellation_reason": "Weather",
                 "carrier_delay_min": None, "nas_delay_min": None}  # fmt: skip
    result, _ = run([second, cancelled], "AA", "100", "2024-01-15")
    assert [leg["origin"] for leg in result["legs"]] == ["JFK", "LAX"]
    first = result["legs"][0]
    assert first["cancellation_reason"] == "Weather" and first["delay_causes_min"] is None


def test_unknown_flight_returns_no_legs():
    result, connection = run([], "DL", "9999", "2024-01-15")
    assert result["legs"] == [] and connection.closed


@pytest.mark.parametrize(
    "value,expected",
    [("AA", "AA"), ("b6", "B6"), ("American Airlines", "AA"), ("delta", "DL"), ("JetBlue", "B6")],
)
def test_airline_code(value, expected):
    assert airline_code(value) == expected


@pytest.mark.parametrize("value", ["", "Al", "Lufthansa"])  # "Al": Alaska or Allegiant
def test_unknown_or_ambiguous_airline_is_rejected(value):
    with pytest.raises(ValueError, match="carrier code"):
        airline_code(value)


@pytest.mark.parametrize(
    "value,expected", [(100, "100"), ("0100", "100"), ("AA100", "100"), ("aa 12", "12")]
)
def test_flight_number(value, expected):
    assert flight(value, "AA") == expected


def test_carrier_with_a_digit_is_a_prefix():
    assert flight("9E 3300", "9E") == "3300"


@pytest.mark.parametrize(
    "value,message", [("0", "number"), ("abc", "number"), ("UA100", "belongs to UA")]
)
def test_bad_flight_number(value, message):
    with pytest.raises(ValueError, match=message):
        flight(value, "AA")


def test_dates():
    assert parse_date("2024-01-15") == parse_date(datetime(2024, 1, 15, 9)) == date(2024, 1, 15)
    with pytest.raises(ValueError, match="yyyy-mm-dd"):
        parse_date("January 15")


def test_bad_arguments_never_connect():
    def connect():
        raise AssertionError("connected")

    with pytest.raises(ValueError):
        lookup_flight("AA", "100", "15/01/2024", connect=connect)


# ── app.sql ────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def no_dotenv(monkeypatch):
    monkeypatch.setattr("app.settings.load_dotenv", lambda *a, **k: None)
    for name in ("SQL_CONNECTION_STRING", "SQL_SERVER", "SQL_DATABASE"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_sql_not_configured(no_dotenv):
    assert sql.sql_settings() is None
    with pytest.raises(RuntimeError, match="not configured"):
        sql.connect()


def test_sql_server_setting_builds_an_entra_connection_string(no_dotenv):
    no_dotenv.setenv("SQL_SERVER", "example.database.windows.net")
    settings = sql.sql_settings()
    assert settings == {"server": "example.database.windows.net", "database": "flightinsight"}
    text = sql.connection_string(settings)
    assert "Server=tcp:example.database.windows.net,1433;" in text
    assert "Database=flightinsight;" in text and "Encrypt=yes;" in text
    assert "Password" not in text and "UID" not in text


def test_connection_string_setting_wins(no_dotenv):
    no_dotenv.setenv("SQL_SERVER", "example.database.windows.net")
    no_dotenv.setenv("SQL_CONNECTION_STRING", "Driver=x;Server=y")
    assert sql.sql_settings() == {"connection_string": "Driver=x;Server=y"}


def test_access_token_is_length_prefixed_utf16():
    class Credential:
        def get_token(self, scope):
            assert scope == sql.TOKEN_SCOPE
            return type("Token", (), {"token": "abc"})()

    packed = sql.access_token(Credential())
    encoded = "abc".encode("utf-16-le")
    assert packed == struct.pack("<I", len(encoded)) + encoded


# ── waking a paused database (error 40613) ─────────────────────────────────────────────


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


WAKING = RuntimeError("[42000] Database 'flightinsight-dev' is not currently available. (40613)")


def attempts(*outcomes):
    """open_once() that returns or raises each outcome in turn; counts the calls."""
    calls = []

    def open_once():
        outcome = outcomes[len(calls)]
        calls.append(outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return open_once, calls


def test_retries_while_the_database_wakes_up():
    clock = FakeClock()
    open_once, calls = attempts(WAKING, WAKING, "connection")
    result = sql.retry_while_waking(open_once, RuntimeError, wait=90, sleep=clock.sleep,
                                    clock=clock)  # fmt: skip
    assert result == "connection" and len(calls) == 3
    assert clock.now == 2 * sql.RETRY_EVERY


def test_gives_up_after_the_wait():
    clock = FakeClock()
    open_once, calls = attempts(*[WAKING] * 20)
    with pytest.raises(RuntimeError, match="40613"):
        sql.retry_while_waking(open_once, RuntimeError, wait=30, sleep=clock.sleep, clock=clock)
    assert clock.now == 30 and len(calls) == 4  # tries at 0, 10, 20 and 30 s


def test_other_errors_are_not_retried():
    clock = FakeClock()
    denied = RuntimeError("Login failed for user '<token-identified principal>'. (18456)")
    open_once, calls = attempts(denied, "connection")
    with pytest.raises(RuntimeError, match="18456"):
        sql.retry_while_waking(open_once, RuntimeError, wait=90, sleep=clock.sleep, clock=clock)
    assert len(calls) == 1 and clock.now == 0


@pytest.mark.parametrize(
    ("weather", "visibility", "wind", "category"),
    [
        (None, 10.0, 26, "High wind"),  # clear sky, but 26 mph is high wind (vw_weather_impact)
        (None, 10.0, 24, "Clear / other"),
        ("-SN BR", 2.0, 30, "Snow"),  # snow wins over wind, as in the view's CASE
        ("TSRA", 3.0, 5, "Thunderstorm"),
        ("BR", 0.5, 5, "Fog / low visibility"),
        ("-RA", 5.0, 5, "Rain"),
        (None, None, None, "No observation"),
    ],
)
def test_weather_category_follows_the_weather_impact_view(weather, visibility, wind, category):
    assert weather_category(weather, visibility, wind) == category
