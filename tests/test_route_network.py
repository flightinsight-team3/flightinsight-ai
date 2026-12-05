"""query_route_network over a small fake graph. No network, no Gremlin."""

import pytest

from app.tools import route_network as rn
from app.tools.route_network import Edge, network_status, query_route_network


def edge(o, d, flights, on_time, delay=5.0):
    return Edge(o, d, flights, on_time, delay, 20240101, 20240131)


EDGES = [
    edge("SEA", "ORD", 300, 0.80),
    edge("SEA", "DEN", 400, 0.90),
    edge("SEA", "JFK", 200, 0.75),
    edge("ORD", "MIA", 250, 0.70),
    edge("DEN", "MIA", 150, 0.85),
    edge("JFK", "MIA", 100, None),
    edge("LGA", "MIA", 120, 0.60),
    edge("MIA", "SEA", 90, 0.82),
]


def ask(kind, origin=None, dest=None, top_n=10):
    return query_route_network(kind, origin, dest, top_n, edges=EDGES)


def test_nonstop_destinations_busiest_first():
    result = ask("nonstop", "Seattle")
    assert result["origin_airports"] == ["SEA"]
    assert [d["dest"] for d in result["destinations"]] == ["DEN", "ORD", "JFK"]
    assert result["destinations"][0]["dest_name"] == "Denver, Denver"
    assert result["period"] == "January 2024"


def test_nonstop_from_a_city_counts_each_destination_once():
    result = ask("nonstop", "New York")  # JFK and LGA both fly to MIA
    assert result["origin_airports"] == ["EWR", "JFK", "LGA"]
    assert result["destinations_total"] == 1
    [mia] = result["destinations"]
    assert mia["dest"] == "MIA" and mia["flights"] == 220
    assert [leg["origin"] for leg in mia["from"]] == ["LGA", "JFK"]  # busiest first
    assert mia["from"][0]["on_time_rate"] == 0.60


def test_hubs_rank_by_destinations_then_departures():
    result = ask("hubs", top_n=2)
    # SEA has 3 destinations; the rest have 1 each, so departures break the tie (ORD 250).
    assert [h["code"] for h in result["hubs"]] == ["SEA", "ORD"]
    assert result["hubs"][0] == {"code": "SEA", "name": "Seattle-Tacoma, Seattle",
                                 "nonstop_destinations": 3, "departures": 900}  # fmt: skip
    assert len(result["hubs"]) == 2


def test_connections_best_chance_of_both_legs_on_time_first():
    result = ask("connections", "SEA", "Miami")
    assert result["direct"] == []
    paths = [p["path"] for p in result["one_stop"]]
    assert paths[:2] == [["SEA", "DEN", "MIA"], ["SEA", "ORD", "MIA"]]  # 0.765 > 0.56
    assert result["one_stop"][0]["both_legs_on_time"] == round(0.9 * 0.85, 4)
    assert paths[-1] == ["SEA", "JFK", "MIA"]  # unknown on-time rate sorts last
    assert "not bookable" in result["note"]


def test_rare_legs_are_left_out_of_the_ranking():
    # SEA→LAX→MIA would rank first (both legs always on time), but LAX→MIA flew 3 times in a
    # 31-day month: fewer than one flight a day, so it is too rare to rank.
    edges = [*EDGES, edge("SEA", "LAX", 500, 1.0), edge("LAX", "MIA", 3, 1.0)]
    result = query_route_network("connections", "SEA", "MIA", edges=edges)
    assert result["min_leg_flights"] == 31
    assert result["one_stop_left_out"] == 1
    assert result["one_stop_total"] == 3
    assert result["one_stop"][0]["path"] == ["SEA", "DEN", "MIA"]
    assert "fewer than 31 flights" in result["note"]


def test_min_leg_flights_is_one_a_day_and_at_least_five():
    assert rn.min_leg_flights(EDGES) == 31
    assert rn.min_leg_flights([Edge("A", "B", 9, 0.5, 1.0, 20240105, 20240107)]) == 5
    assert rn.min_leg_flights([Edge("A", "B", 9, 0.5, 1.0)]) == 5  # no dates


def test_each_leg_rate_is_written_out():
    best = ask("connections", "SEA", "MIA")["one_stop"][0]
    assert best["summary"] == (
        "SEA→DEN 90.00% on time (400 flights); "
        "DEN→MIA 85.00% on time (150 flights); both legs 76.50%"
    )
    unknown = ask("connections", "SEA", "MIA")["one_stop"][-1]
    assert "JFK→MIA unknown on time" in unknown["summary"]


def test_connections_from_a_city_with_several_airports():
    result = ask("connections", "New York", "MIA")
    assert result["origin_airports"] == ["EWR", "JFK", "LGA"]
    assert [d["origin"] for d in result["direct"]] == ["LGA", "JFK"]  # busiest first


def test_direct_route_is_reported():
    result = ask("connections", "MIA", "SEA")
    assert [(d["origin"], d["dest"]) for d in result["direct"]] == [("MIA", "SEA")]


@pytest.mark.parametrize(
    "args,message",
    [
        (("route",), "kind must be"),
        (("nonstop",), "needs an origin"),
        (("connections", "SEA"), "needs a dest"),
        (("nonstop", "Portland"), "30 airports"),
        (("hubs", None, None, 0), "top_n"),
    ],
)
def test_bad_arguments_raise(args, message):
    with pytest.raises(ValueError, match=message):
        ask(*args)


def test_fetch_edges_reads_graphson_and_tolerates_missing_properties():
    class FakeResult:
        def __init__(self, rows):
            self.rows = rows

        def all(self):
            return self

        def result(self):
            return self.rows

    class FakeClient:
        def __init__(self):
            self.calls = []

        def submit(self, query, bindings):
            self.calls.append((query, bindings))
            return FakeResult([
                {"outV": "sea", "inV": "ord", "properties": {"flights": 300, "on_time_rate": 0.8}},
                {"outV": "ORD", "inV": "MIA", "properties": {"flights": 250,
                 "first_date_key": 20240101.0, "last_date_key": 20240131.0}},
            ])  # fmt: skip

    client = FakeClient()
    edges = rn.fetch_edges(client, 2024)
    assert client.calls[0][1] == {"edge_year": 2024}
    assert edges[0] == Edge("SEA", "ORD", 300, 0.8, None)
    assert edges[1].on_time_rate is None
    assert (edges[1].first_date, edges[1].last_date) == (20240101, 20240131)


def test_network_status():
    assert network_status(lambda: EDGES) == "ready (8 routes, January 2024)"
    assert network_status(lambda: []).startswith("not loaded yet")

    def broken():
        raise ConnectionError("no network")

    assert network_status(broken) == "unavailable (ConnectionError)"


def test_settings_accept_both_names(monkeypatch):
    for name in ("COSMOS_GREMLIN_ENDPOINT", "COSMOS_GREMLIN_KEY", "GREMLIN_HOST", "GREMLIN_KEY",
                 "COSMOS_GREMLIN_DATABASE", "COSMOS_GREMLIN_GRAPH"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("app.settings.load_dotenv", lambda: None)
    assert rn.gremlin_settings() is None
    monkeypatch.setenv("GREMLIN_HOST", "g.example.com")
    monkeypatch.setenv("GREMLIN_KEY", "k")
    assert rn.gremlin_settings()["endpoint"] == "wss://g.example.com:443/"
    monkeypatch.setenv("COSMOS_GREMLIN_ENDPOINT", "wss://other:443/")
    assert rn.gremlin_settings()["endpoint"] == "wss://other:443/"
    assert rn.gremlin_settings()["graph"] == "route_network"


def test_period_spans_months_and_falls_back_to_the_year():
    feb = Edge("SEA", "ORD", 1, 0.8, None, 20240201, 20240229)
    assert rn.period([EDGES[0], feb]) == "January–February 2024"
    dec = Edge("SEA", "ORD", 1, 0.8, None, 20231201, 20231231)
    assert rn.period([dec, EDGES[0]]) == "December 2023–January 2024"
    assert rn.period([Edge("SEA", "ORD", 1, 0.8, None)]) == "2024"


def fake_airlines(found, days=31):
    calls = []

    def airlines(period, origins, dests, *, fetch=None):
        calls.append((period, origins, dests))
        return {"airlines": found, "days": days}

    return airlines, calls


def test_nonstop_rows_get_airlines_and_flights_per_day():
    airlines, calls = fake_airlines({("SEA", "DEN"): [("UA", 250), ("WN", 150)],
                                     ("SEA", "ORD"): [("AA", 300)]})  # fmt: skip
    result = query_route_network("nonstop", "SEA", edges=EDGES, airlines=airlines)

    [(period, origins, dests)] = calls
    assert (period.start.isoformat(), period.end.isoformat()) == ("2024-01-01", "2024-01-31")
    assert origins == ["SEA"] and dests == ["DEN", "JFK", "ORD"]
    den, ord_, jfk = result["destinations"]
    assert den["airlines"] == ["United Airlines", "Southwest Airlines"]
    assert den["flights_per_day"] == round(400 / 31, 1)
    assert ord_["airlines"] == ["American Airlines"]
    assert jfk["airlines"] == []  # no airline rows found for it


def test_city_nonstop_rows_combine_the_airlines_of_each_airport():
    airlines, _ = fake_airlines({("JFK", "MIA"): [("AA", 60), ("B6", 40)],
                                 ("LGA", "MIA"): [("B6", 70), ("DL", 50)]})  # fmt: skip
    [mia] = query_route_network("nonstop", "New York", edges=EDGES,
                                airlines=airlines)["destinations"]  # fmt: skip
    assert mia["airlines"] == ["JetBlue", "American Airlines", "Delta Air Lines"]
    assert mia["flights_per_day"] == round(220 / 31, 1)
    assert [leg["airlines"] for leg in mia["from"]] == [
        ["JetBlue", "Delta Air Lines"],
        ["American Airlines", "JetBlue"],
    ]


def test_connection_legs_get_airlines():
    airlines, calls = fake_airlines({("SEA", "DEN"): [("UA", 400)], ("DEN", "MIA"): [("F9", 150)]})
    result = query_route_network("connections", "SEA", "MIA", edges=EDGES, airlines=airlines)
    best = result["one_stop"][0]
    assert [leg["airlines"] for leg in best["legs"]] == [["United Airlines"], ["Frontier Airlines"]]


def test_without_the_database_the_network_answer_still_comes_back():
    def broken(*args, **kwargs):
        raise ConnectionError("paused")

    result = query_route_network("nonstop", "SEA", edges=EDGES, airlines=broken)
    assert len(result["destinations"]) == 3
    assert "airlines not available" in result["airlines_note"]


def test_rare_direct_routes_are_flagged():
    edges = [*EDGES, edge("SEA", "MIA", 3, 1.0)]  # 3 flights in January: less than one a day
    result = query_route_network("connections", "SEA", "MIA", edges=edges)
    [direct] = result["direct"]
    assert direct["few_flights"] is True and "few_flights" in result["note"]
    nonstop = query_route_network("nonstop", "SEA", edges=edges)
    rare = {d["dest"]: d.get("few_flights") for d in nonstop["destinations"]}
    assert rare == {"DEN": None, "ORD": None, "JFK": None, "MIA": True}
    assert nonstop["few_flights_below"] == 31
