"""get_flight_schedule over fake SQL rows. No database."""

import pytest

from app.tools.schedule import get_flight_schedule


def row(carrier, number, dep_minute, days, *, origin="BOS", dest="DCA", dep_utc,
        arr_utc, dep_local, minutes=109, first=20240115, last=20240121):  # fmt: skip
    return {"carrier_code": carrier, "flight_number": number, "origin": origin, "dest": dest,
            "dep_minute": dep_minute, "days": days, "flights": days,
            "first_dep_utc": dep_utc, "first_arr_utc": arr_utc, "first_dep_local": dep_local,
            "minutes": minutes, "first_date_key": first, "last_date_key": last}  # fmt: skip


ROWS = [
    row("B6", "455", 9 * 60, 7, dep_utc="2024-01-15T14:00:00",
        arr_utc="2024-01-15T15:46:00", dep_local="2024-01-15T09:00:00", minutes=106),
    row("AA", "2159", 5 * 60 + 40, 7, dep_utc="2024-01-15T10:40:00",
        arr_utc="2024-01-15T12:29:00", dep_local="2024-01-15T05:40:00"),
    # YX 5701 left at 9:05 on six days and 8:55 on one: one flight, at 9:05
    row("YX", "5701", 9 * 60 + 5, 6, dep_utc="2024-01-16T14:05:00",
        arr_utc="2024-01-16T16:00:00", dep_local="2024-01-16T09:05:00", minutes=115),
    row("YX", "5701", 8 * 60 + 55, 1, dep_utc="2024-01-15T13:55:00",
        arr_utc="2024-01-15T15:50:00", dep_local="2024-01-15T08:55:00", minutes=115),
    # the same number again in the afternoon is a different flight
    row("YX", "5701", 15 * 60, 1, dep_utc="2024-01-15T20:00:00",
        arr_utc="2024-01-15T21:56:00", dep_local="2024-01-15T15:00:00", minutes=116),
]  # fmt: skip


class FakeSql:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def __call__(self, queries):
        self.calls.extend(queries)
        return [self.rows]


def test_schedule_lists_each_flight_in_local_time_earliest_first():
    sql = FakeSql(ROWS)
    result = get_flight_schedule("Boston", "DCA", "2024-01-15", "2024-01-21", fetch=sql)

    [(query, params)] = sql.calls
    assert params == ("BOS", "DCA", 20240115, 20240121)
    assert result["period"] == "January 15–21, 2024" and result["days"] == 7
    assert result["flights"] == 22 and result["flights_per_day"] == round(22 / 7, 1)
    first, second, third, fourth = result["schedule"]
    assert first == {"airline": "American Airlines", "flight": "AA 2159", "origin": "BOS",
                     "dest": "DCA", "departure": "5:40 AM EST", "arrival": "7:29 AM EST",
                     "flight_time": "1h 49m", "days_flown": 7}  # fmt: skip
    assert second["flight"] == "B6 455"
    assert (third["flight"], third["departure"], third["days_flown"]) == (
        "YX 5701", "9:05 AM EST", 7)  # fmt: skip
    assert (fourth["flight"], fourth["departure"]) == ("YX 5701", "3:00 PM EST")
    assert result["first_departure"] == "5:40 AM EST (AA 2159 to DCA, flew 7 of 7 days)"
    assert result["last_departure"] == "3:00 PM EST (YX 5701 to DCA, flew 1 of 7 days)"
    assert "not current" in result["note"]


def test_airlines_are_busiest_first():
    result = get_flight_schedule("BOS", "DCA", "2024-01-15", "2024-01-21", fetch=FakeSql(ROWS))
    airlines = [(a["airline"], a["flights"]) for a in result["airlines"]]
    assert airlines[0] == ("Republic Airways", 8)  # YX: 6 + 1 + 1 flights
    assert sorted(n for _, n in airlines[1:]) == [7, 7]


def test_overnight_arrival_is_marked_next_day():
    red_eye = row("B6", "1316", 23 * 60 + 59, 1, origin="LAX", dest="JFK",
                  dep_utc="2024-01-16T07:59:00", arr_utc="2024-01-16T13:30:00",
                  dep_local="2024-01-15T23:59:00", minutes=331, first=20240115,
                  last=20240115)  # fmt: skip
    result = get_flight_schedule("LAX", "JFK", "2024-01-15", fetch=FakeSql([red_eye]))
    [flight] = result["schedule"]
    assert flight["departure"] == "11:59 PM PST"
    assert flight["arrival"] == "8:30 AM EST (+1 day)"
    assert flight["flight_time"] == "5h 31m"


def test_without_dates_every_loaded_day_counts_and_airline_filters():
    sql = FakeSql([{**r, "first_date_key": 20240101, "last_date_key": 20240229} for r in ROWS])
    result = get_flight_schedule("BOS", "DCA", airline="JetBlue", fetch=sql)
    [(query, params)] = sql.calls
    assert "date_key >=" not in query and "carrier_code = ?" in query
    assert params == ("BOS", "DCA", "B6")
    assert result["period"] == "January–February 2024" and result["days"] == 60


def test_no_flights_returns_an_empty_schedule():
    result = get_flight_schedule("BOS", "DCA", "2024-05-01", fetch=FakeSql([]))
    assert result["schedule"] == [] and result["period"] == "May 1, 2024"


def test_same_airport_is_rejected():
    with pytest.raises(ValueError, match="same airport"):
        get_flight_schedule("BOS", "BOS", fetch=FakeSql([]))
