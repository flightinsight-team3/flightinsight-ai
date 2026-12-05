"""Statistics tools for date ranges that are not whole months: answered from the flight rows
in Azure SQL (fake runner), while whole months still use the Cosmos documents. No network."""

import pytest

from app.tools import flight_stats
from app.tools.delay_breakdown import get_delay_breakdown
from app.tools.period import parse_period
from app.tools.route_network import Edge, query_route_network
from app.tools.route_stats import get_city_route_stats
from app.tools.weather_impact import DATES_QUERY, QUERY, get_weather_impact


def measures(flights, completed, on_time, delay_total, cancelled=0, first=20240105,
             last=20240110, **keys):  # fmt: skip
    return {**keys, "flights": flights, "cancelled": cancelled, "diverted": 0,
            "completed": completed, "on_time": on_time, "arr_delay_total": delay_total,
            "first_date_key": first, "last_date_key": last}  # fmt: skip


class FakeSql:
    """Answers each query by what it selects; records the queries and parameters."""

    def __init__(self, **results):
        self.results, self.calls = results, []

    def __call__(self, queries):
        self.calls.extend(queries)
        return [self.results[self.kind(q)] for q, _ in queries]

    @staticmethod
    def kind(query):
        for key, marker in (
            ("p90", "PERCENTILE"),
            ("causes", "cause_code"),
            ("hours", "dep_local_hour"),
            ("groups", "group_key"),
            ("airlines", "carrier_code,"),
            ("pairs", "SELECT origin, dest,"),
        ):
            if marker in query:
                return key
        raise AssertionError(query)  # fmt: skip


def no_cosmos(*args, **kwargs):
    raise AssertionError("a date range must not read the monthly documents")


# ── route statistics ────────────────────────────────────────────────────────────────────


def route_sql():
    return FakeSql(
        airlines=[
            measures(10, 8, 4, 160.0, cancelled=2, origin="SEA", dest="EWR", carrier_code="AS"),
            measures(12, 12, 9, 60.0, origin="SEA", dest="EWR", carrier_code="UA"),
            measures(20, 20, 18, 40.0, origin="SEA", dest="JFK", carrier_code="DL"),
        ],
        causes=[{"origin": "SEA", "dest": "EWR", "cause_code": "carrier", "minutes": 30},
                {"origin": "SEA", "dest": "EWR", "cause_code": "weather", "minutes": 10}],
        hours=[{"origin": "SEA", "dest": "EWR", "dep_local_hour": h, "completed": c,
                "on_time": o} for h, c, o in ((6, 4, 4), (9, 5, 3), (12, 3, 3), (22, 2, 2),
                                               (15, 4, 1))],
        p90=[{"origin": "SEA", "dest": "EWR", "p90_arr_delay_min": 41.27}],
    )  # fmt: skip


def test_route_stats_for_days_come_from_sql():
    sql = route_sql()
    result = get_city_route_stats("Seattle", "New York", "2024-01-05", "2024-01-10",
                                  lookup=no_cosmos, fetch=sql)  # fmt: skip

    assert result["period"] == "January 5–10, 2024" and "combined_by_month" not in result
    assert all(params == (20240105, 20240110, "SEA", "EWR", "JFK", "LGA")
               for _, params in sql.calls)  # fmt: skip
    ewr, jfk = result["routes"]
    assert ewr["id"] == "SEA-EWR" and ewr["period"] == "January 5–10, 2024"
    assert ewr["totals"] == {"flights": 22, "on_time_rate": round(13 / 20, 4),
                             "avg_arr_delay_min": 11.0, "cancel_rate": round(2 / 22, 4),
                             "p90_arr_delay_min": 41.3}  # fmt: skip
    assert [a["carrier_code"] for a in ewr["by_airline"]] == ["UA", "AS"]  # busiest first
    assert ewr["by_airline"][1]["on_time_rate"] == 0.5
    assert ewr["delay_causes_share"]["airline"] == 0.75
    assert ewr["best_departure_hours"] == [6, 9, 12]
    assert jfk["delay_causes_share"] == "no delay minutes in this period"
    assert "not_loaded" not in ewr
    combined = result["combined"]
    assert combined["flights"] == 42 and combined["on_time_rate"] == round(31 / 40, 4)
    assert combined["delay_causes_share"]["weather"] == 0.25
    airlines = {a["carrier_code"]: a["flights"] for a in combined["by_airline"]}
    assert sum(airlines.values()) == 42  # each airline added up across both routes
    assert "data_note" not in result


def test_best_hours_need_three_flights_and_are_in_clock_order():
    hours = {6: (4, 4), 9: (5, 3), 12: (3, 3), 22: (2, 2), 15: (4, 1)}
    assert flight_stats.best_hours(hours) == [6, 9, 12]  # 22 has too few; 15 is worst
    assert flight_stats.best_hours({7: (5, 5), 8: (3, 3)}) == [7, 8]
    assert flight_stats.best_hours({7: (5, 4), 8: (10, 8)}) == [7, 8]
    assert flight_stats.best_hours({7: (2, 2)}) is None


def test_whole_months_still_use_the_documents():
    seen = []

    def lookup(origin, dest, start, end):
        seen.append((origin, dest, start, end))
        return []

    def no_sql(queries):
        raise AssertionError("a whole month must not query SQL")

    result = get_city_route_stats("SEA", "JFK", "2024-01-01", "2024-02-29",
                                  lookup=lookup, fetch=no_sql)  # fmt: skip
    assert seen == [("SEA", "JFK", 202401, 202402)] and result["period"] == "January–February 2024"


# ── rankings ────────────────────────────────────────────────────────────────────────────


def test_delay_ranking_for_days_with_airport_causes():
    sql = FakeSql(
        groups=[measures(200, 200, 100, 6000.0, group_key="ORD", first=20240220,
                         last=20240229),
                measures(150, 150, 135, 300.0, group_key="SEA")],
        causes=[{"group_key": "ORD", "cause_code": "weather", "minutes": 90},
                {"group_key": "ORD", "cause_code": "nas", "minutes": 10}],
    )  # fmt: skip
    result = get_delay_breakdown("origin", "2024-02-20", "2024-03-10", fetch=sql,
                                 container=no_cosmos)  # fmt: skip

    assert result["period"] == "February 20 – March 10, 2024" and "months" not in result
    assert result["data_note"].startswith("the loaded data only covers February 20–29, 2024")
    ord_, sea = result["ranking"]
    assert ord_["code"] == "ORD" and ord_["avg_arr_delay_min"] == 30.0
    assert ord_["delay_causes_share"]["weather"] == 0.9
    assert sea["on_time_rate"] == 0.9 and "delay_causes_share" not in sea
    assert "GROUP BY origin" in sql.calls[0][0]


def test_airline_ranking_for_days_skips_causes():
    sql = FakeSql(groups=[measures(120, 100, 50, 900.0, group_key="AA")])
    result = get_delay_breakdown("airline", "2024-01-15", "2024-01-21", fetch=sql)
    assert len(sql.calls) == 1 and "GROUP BY carrier_code" in sql.calls[0][0]
    assert result["ranking"][0]["name"].startswith("American")
    assert result["ranking"][0]["cancel_rate"] == round(0 / 120, 4)


# ── weather ─────────────────────────────────────────────────────────────────────────────


class FakeConnection:
    def __init__(self, rows):
        self.rows, self.executed = rows, []
        self.description = [(name,) for name in rows[0]] if rows else []

    def cursor(self):
        return self

    def execute(self, query, *params):
        self.executed.append((query, params))

    def fetchall(self):
        return [tuple(r.values()) for r in self.rows]

    def close(self):
        pass


def test_weather_for_days_counts_flight_rows():
    rows = [
        {"month_key": 202401, "origin_condition": "Snow", "flights": 100, "cancel_rate": 0.1,
         "on_time_rate": 0.4, "avg_dep_delay_min": 50.0, "avg_arr_delay_min": 60.0,
         "first_date_key": 20240108, "last_date_key": 20240114},
        {"month_key": 202401, "origin_condition": "Clear / other", "flights": 900,
         "cancel_rate": 0.01, "on_time_rate": 0.8, "avg_dep_delay_min": 8.0,
         "avg_arr_delay_min": 7.5, "first_date_key": 20240108, "last_date_key": 20240114},
    ]  # fmt: skip
    connection = FakeConnection(rows)
    result = get_weather_impact("2024-01-08", "2024-01-14", connect=lambda: connection)

    assert connection.executed == [(DATES_QUERY, (20240108, 20240114))]
    assert result["period"] == "January 8–14, 2024" and "months" not in result
    snow = result["conditions"][0]
    assert snow["extra_arr_delay_min_vs_clear"] == 52.5 and "data_note" not in result


def test_weather_for_whole_months_reads_the_view():
    connection = FakeConnection([])
    get_weather_impact("2024-01-01", "2024-01-31", connect=lambda: connection)
    assert connection.executed == [(QUERY, (202401, 202401))]


def test_weather_rule_matches_the_view():
    with open("sql/FlightInsight/Views/vw_weather_impact.sql", encoding="utf-8") as f:
        view = " ".join(f.read().split())
    for label in ("'Snow'", "'Thunderstorm'", "'Fog / low visibility'", "'Rain'",
                  "'High wind'", "'Clear / other'", "'No observation'", "'%SN%'",
                  "origin_visibility_mi < 1", "origin_wind_gust_mph >= 35"):  # fmt: skip
        assert label in view and label in " ".join(DATES_QUERY.split())


# ── route network ───────────────────────────────────────────────────────────────────────

EDGES = [Edge("SEA", "MIA", 600, 0.7, 2.0), Edge("SEA", "PHX", 900, 0.8, 1.0),
         Edge("PHX", "MIA", 700, 0.85, 3.0), Edge("SEA", "DEN", 800, 0.9, 1.0),
         Edge("DEN", "MIA", 400, 0.9, 1.0)]  # fmt: skip


def network_sql():
    return FakeSql(pairs=[
        measures(15, 12, 4, 420.0, origin="SEA", dest="MIA"),
        measures(60, 60, 54, 60.0, origin="SEA", dest="PHX"),
        measures(40, 40, 20, 400.0, origin="PHX", dest="MIA"),
        measures(50, 50, 40, 100.0, origin="SEA", dest="DEN"),
        measures(0, 0, 0, None, origin="DEN", dest="MIA"),  # no flights those days
    ])  # fmt: skip


def test_connections_for_days_are_recounted():
    sql = network_sql()
    result = query_route_network("connections", "SEA", "MIA", 10, "2024-01-05", "2024-01-10",
                                 edges=EDGES, fetch=sql)  # fmt: skip

    assert result["period"] == "January 5–10, 2024"
    assert sql.calls[0][1] == (20240105, 20240110)
    direct = result["direct"][0]
    assert (direct["flights"], direct["on_time_rate"]) == (15, round(4 / 12, 4))
    assert direct["avg_arr_delay_min"] == 35.0
    assert [p["via"].split(",")[0] for p in result["one_stop"]] == ["Phoenix Sky Harbor"]
    assert result["one_stop"][0]["both_legs_on_time"] == round(0.9 * 0.5, 4)


def test_nonstop_and_hubs_for_days_drop_routes_without_flights():
    nonstop = query_route_network("nonstop", "DEN", None, 10, "2024-01-05", "2024-01-10",
                                  edges=EDGES, fetch=network_sql())  # fmt: skip
    assert nonstop["destinations_total"] == 0
    hubs = query_route_network("hubs", None, None, 10, "2024-01-05", "2024-01-10",
                               edges=EDGES, fetch=network_sql())  # fmt: skip
    assert hubs["hubs"][0] == {"code": "SEA", "name": "Seattle-Tacoma, Seattle",
                               "nonstop_destinations": 3, "departures": 125}  # fmt: skip


class FakeContainer:
    def __init__(self, docs):
        self.docs, self.calls = docs, []

    def query_items(self, query, **options):
        self.calls.append(options["parameters"])
        return iter(self.docs)


def test_network_for_whole_months_uses_the_documents():
    def doc(o, d, month, flights, on_time):
        return {"origin": o, "dest": d, "month_key": month,
                "totals": {"flights": flights, "completed_flights": flights, "cancelled": 0,
                           "on_time_rate": on_time, "avg_arr_delay_min": 4.0}}  # fmt: skip

    container = FakeContainer([doc("SEA", "MIA", 202401, 69, 0.6)])
    result = query_route_network("nonstop", "SEA", None, 10, "202401", edges=EDGES,
                                 container=container, fetch=no_cosmos)  # fmt: skip
    assert container.calls == [[{"name": "@start", "value": 202401},
                                {"name": "@end", "value": 202401}]]  # fmt: skip
    assert result["period"] == "January 2024" and result["destinations_total"] == 1
    assert result["destinations"][0]["on_time_rate"] == 0.6


def test_network_without_dates_keeps_the_graph_numbers():
    result = query_route_network("nonstop", "SEA", None, 10, edges=EDGES)
    assert result["destinations"][0]["flights"] == 900 and result["period"] == "2024"


@pytest.mark.parametrize("start", ["July", "2024-02-30"])
def test_bad_dates_raise_before_any_query(start):
    with pytest.raises(ValueError, match="start must be"):
        query_route_network("hubs", start=start, edges=EDGES, fetch=no_cosmos)


def test_route_airlines_lists_each_route_busiest_first_and_counts_days():
    seen = []

    def fetch(queries):
        seen.extend(queries)
        return [[
            {"origin": "BOS", "dest": "DCA", "carrier_code": "AA", "flights": 27,
             "first_date_key": 20240115, "last_date_key": 20240121},
            {"origin": "BOS", "dest": "DCA", "carrier_code": "B6", "flights": 77,
             "first_date_key": 20240115, "last_date_key": 20240121},
        ]]  # fmt: skip

    found = flight_stats.route_airlines(parse_period("2024-01-15", "2024-01-21"), ["BOS"],
                                        ["DCA", "LGA"], fetch=fetch)  # fmt: skip
    assert seen[0][1] == (20240115, 20240121, "BOS", "DCA", "LGA")
    assert found == {"airlines": {("BOS", "DCA"): [("B6", 77), ("AA", 27)]}, "days": 7}
