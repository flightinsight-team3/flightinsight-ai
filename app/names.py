"""Names the agent needs: the 30 airports in the data set (with their cities) and BTS carrier
codes, so city names in a question become airport codes and answers show airline names.

The airport codes must match functions/etl/config.py TOP30_AIRPORTS (a test checks this).
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

# IATA code -> (city, airport name)
AIRPORTS: dict[str, tuple[str, str]] = {
    "ATL": ("Atlanta", "Hartsfield-Jackson Atlanta"),
    "AUS": ("Austin", "Austin-Bergstrom"),
    "BNA": ("Nashville", "Nashville"),
    "BOS": ("Boston", "Logan"),
    "BWI": ("Baltimore", "Baltimore/Washington"),
    "CLT": ("Charlotte", "Charlotte Douglas"),
    "DCA": ("Washington", "Reagan National"),
    "DEN": ("Denver", "Denver"),
    "DFW": ("Dallas-Fort Worth", "Dallas/Fort Worth"),
    "DTW": ("Detroit", "Detroit Metropolitan"),
    "EWR": ("New York", "Newark Liberty"),
    "FLL": ("Fort Lauderdale", "Fort Lauderdale-Hollywood"),
    "IAD": ("Washington", "Dulles"),
    "IAH": ("Houston", "George Bush Intercontinental"),
    "JFK": ("New York", "John F. Kennedy"),
    "LAS": ("Las Vegas", "Harry Reid"),
    "LAX": ("Los Angeles", "Los Angeles"),
    "LGA": ("New York", "LaGuardia"),
    "MCO": ("Orlando", "Orlando"),
    "MDW": ("Chicago", "Midway"),
    "MIA": ("Miami", "Miami"),
    "MSP": ("Minneapolis-St. Paul", "Minneapolis-Saint Paul"),
    "ORD": ("Chicago", "O'Hare"),
    "PHL": ("Philadelphia", "Philadelphia"),
    "PHX": ("Phoenix", "Phoenix Sky Harbor"),
    "SAN": ("San Diego", "San Diego"),
    "SEA": ("Seattle", "Seattle-Tacoma"),
    "SFO": ("San Francisco", "San Francisco"),
    "SLC": ("Salt Lake City", "Salt Lake City"),
    "TPA": ("Tampa", "Tampa"),
}

# IATA code -> IANA time zone, from airportsdata as in the ETL's UTC conversion (a test checks).
# Answers show every time in the local time of its airport, so the LLM never converts zones.
TIME_ZONES: dict[str, str] = {
    "ATL": "America/New_York", "AUS": "America/Chicago", "BNA": "America/Chicago",
    "BOS": "America/New_York", "BWI": "America/New_York", "CLT": "America/New_York",
    "DCA": "America/New_York", "DEN": "America/Denver", "DFW": "America/Chicago",
    "DTW": "America/New_York", "EWR": "America/New_York", "FLL": "America/New_York",
    "IAD": "America/New_York", "IAH": "America/Chicago", "JFK": "America/New_York",
    "LAS": "America/Los_Angeles", "LAX": "America/Los_Angeles", "LGA": "America/New_York",
    "MCO": "America/New_York", "MDW": "America/Chicago", "MIA": "America/New_York",
    "MSP": "America/Chicago", "ORD": "America/Chicago", "PHL": "America/New_York",
    "PHX": "America/Phoenix", "SAN": "America/Los_Angeles", "SEA": "America/Los_Angeles",
    "SFO": "America/Los_Angeles", "SLC": "America/Denver", "TPA": "America/New_York",
}  # fmt: skip


def local_time(utc: str | datetime | None, airport: str) -> str | None:
    """A UTC time as the airport's local time with its zone, on a 12-hour clock so the answer
    can quote it as is: "2024-01-15 9:45 AM MST" (a bare "16:37" was once quoted as "4:37").
    Daylight saving is handled by zoneinfo (MDT in summer). None stays None; an airport outside
    the 30 keeps UTC, labelled as such."""
    if utc in (None, ""):
        return None
    moment = utc if isinstance(utc, datetime) else datetime.fromisoformat(str(utc))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    zone = TIME_ZONES.get(str(airport or "").upper())
    if zone is None:
        return f"{_clock(moment.astimezone(UTC))} UTC"
    local = moment.astimezone(ZoneInfo(zone))
    return f"{_clock(local)} {local.tzname()}"


def _clock(moment: datetime) -> str:
    """ "2024-01-15 9:45 AM", "2024-01-16 12:56 AM", "2024-01-15 12:05 PM"."""
    hour = moment.hour % 12 or 12
    return f"{moment:%Y-%m-%d} {hour}:{moment:%M} {'AM' if moment.hour < 12 else 'PM'}"


# Other ways people name a city -> the city as written in AIRPORTS
CITY_ALIASES = {
    "nyc": "New York",
    "new york city": "New York",
    "newark": "New York",
    "washington dc": "Washington",
    "washington d.c.": "Washington",
    "dc": "Washington",
    "dallas": "Dallas-Fort Worth",
    "fort worth": "Dallas-Fort Worth",
    "minneapolis": "Minneapolis-St. Paul",
    "st. paul": "Minneapolis-St. Paul",
    "saint paul": "Minneapolis-St. Paul",
    "las vegas": "Las Vegas",
    "vegas": "Las Vegas",
    "la": "Los Angeles",
    "sf": "San Francisco",
}

# BTS reporting carrier code -> airline name
AIRLINES = {
    "9E": "Endeavor Air",
    "AA": "American Airlines",
    "AS": "Alaska Airlines",
    "B6": "JetBlue",
    "C5": "CommuteAir",
    "DL": "Delta Air Lines",
    "F9": "Frontier Airlines",
    "G4": "Allegiant Air",
    "G7": "GoJet Airlines",
    "HA": "Hawaiian Airlines",
    "MQ": "Envoy Air",
    "NK": "Spirit Airlines",
    "OH": "PSA Airlines",
    "OO": "SkyWest Airlines",
    "PT": "Piedmont Airlines",
    "QX": "Horizon Air",
    "UA": "United Airlines",
    "WN": "Southwest Airlines",
    "YV": "Mesa Airlines",
    "YX": "Republic Airways",
    "ZW": "Air Wisconsin",
}


def resolve_airports(value: str) -> list[str]:
    """An airport code or a city name -> the airport codes in the data set.

    "ORD" -> ["ORD"]; "Chicago" -> ["MDW", "ORD"]; "New York" -> ["EWR", "JFK", "LGA"].
    Raises ValueError for anything outside the 30 airports."""
    text = str(value or "").strip()
    code = text.upper()
    if code in AIRPORTS:
        return [code]
    city = CITY_ALIASES.get(text.lower(), text)
    codes = sorted(c for c, (name, _) in AIRPORTS.items() if name.lower() == city.lower())
    if not codes:
        raise ValueError(
            f"{value!r} is not one of the 30 airports in the data set. "
            f"Use a code or city from: {airport_list()}"
        )
    return codes


def airport_list() -> str:
    """One line per city for the prompt: "New York: EWR (Newark Liberty), JFK (...), ..."."""
    by_city: dict[str, list[str]] = {}
    for code, (city, name) in sorted(AIRPORTS.items()):
        by_city.setdefault(city, []).append(f"{code} ({name})")
    return "; ".join(f"{city}: {', '.join(codes)}" for city, codes in sorted(by_city.items()))


def airline_name(code: str) -> str:
    return AIRLINES.get(code, code)
