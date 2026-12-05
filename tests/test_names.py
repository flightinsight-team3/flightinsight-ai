"""Airport and airline names used by the agent. No network."""

import pytest

from app.names import AIRPORTS, airline_name, airport_list, resolve_airports
from etl.config import TOP30_AIRPORTS


def test_airports_match_the_etl_top30():
    assert set(AIRPORTS) == set(TOP30_AIRPORTS)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("ORD", ["ORD"]),
        (" sea ", ["SEA"]),
        ("Chicago", ["MDW", "ORD"]),
        ("new york", ["EWR", "JFK", "LGA"]),
        ("NYC", ["EWR", "JFK", "LGA"]),
        ("Washington DC", ["DCA", "IAD"]),
        ("Dallas", ["DFW"]),
        ("Salt Lake City", ["SLC"]),
    ],
)
def test_resolve_airports(value, expected):
    assert resolve_airports(value) == expected


@pytest.mark.parametrize("value", ["Portland", "XYZ", ""])
def test_unknown_airport_lists_the_choices(value):
    with pytest.raises(ValueError, match="30 airports"):
        resolve_airports(value)


def test_airport_list_names_every_airport_once():
    listing = airport_list()
    assert all(listing.count(f"{code} (") == 1 for code in AIRPORTS)
    assert "Chicago: MDW (Midway), ORD (O'Hare)" in listing


def test_airline_name_falls_back_to_the_code():
    assert airline_name("DL") == "Delta Air Lines"
    assert airline_name("ZZ") == "ZZ"


def test_time_zones_match_the_etl_source():
    """The same airportsdata time zones the ETL used to convert BTS local times to UTC."""
    from app.names import TIME_ZONES
    from etl.airports import load_airport_timezones

    zones = load_airport_timezones()
    assert set(TIME_ZONES) == set(AIRPORTS)
    assert {code: zones[code] for code in TIME_ZONES} == TIME_ZONES


@pytest.mark.parametrize(
    "utc,airport,expected",
    [
        ("2024-01-15T16:45:00", "SLC", "2024-01-15 9:45 AM MST"),
        ("2024-07-15T16:45:00", "SLC", "2024-07-15 10:45 AM MDT"),  # daylight saving
        ("2024-07-15T16:45:00", "PHX", "2024-07-15 9:45 AM MST"),  # Arizona has none
        ("2024-01-16T04:30:00", "LAX", "2024-01-15 8:30 PM PST"),  # previous local day
        ("2024-03-10T07:30:00", "ORD", "2024-03-10 1:30 AM CST"),  # an hour before the switch
        ("2024-03-10T08:30:00", "ORD", "2024-03-10 3:30 AM CDT"),
        ("2024-01-15T18:05:00", "ORD", "2024-01-15 12:05 PM CST"),  # noon
        ("2024-01-16T07:56:00", "PHX", "2024-01-16 12:56 AM MST"),  # just after midnight
        (None, "ORD", None),
        ("2024-01-15T21:00:00", "HNL", "2024-01-15 9:00 PM UTC"),  # not one of the 30
    ],
)
def test_local_time(utc, airport, expected):
    from app.names import local_time

    assert local_time(utc, airport) == expected
