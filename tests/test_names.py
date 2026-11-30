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
