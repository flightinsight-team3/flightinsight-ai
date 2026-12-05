"""get_route_delay_stats query building and validation, with a fake container. No network."""

import pytest

from app.tools.route_stats import get_city_route_stats, get_route_delay_stats


class FakeContainer:
    def __init__(self, results=()):
        self.results, self.calls = list(results), []

    def query_items(self, query, **options):
        self.calls.append((query, options))
        return iter(self.results)


def test_single_month_query_targets_origin_partition():
    doc = {"id": "ATL-ORD-202401", "month_key": 202401, "_rid": "x", "_ts": 1}
    container = FakeContainer([doc])

    found = get_route_delay_stats(" atl", "ord", "2024-01", container=container)

    query, options = container.calls[0]
    assert found == [{"id": "ATL-ORD-202401", "month_key": 202401}]  # Cosmos "_" fields dropped
    assert options["partition_key"] == "ATL"
    params = {p["name"]: p["value"] for p in options["parameters"]}
    assert params == {"@origin": "ATL", "@dest": "ORD", "@start": 202401, "@end": 202401}
    assert "ATL" not in query and query.endswith("ORDER BY c.month_key")


def test_month_range():
    container = FakeContainer()
    assert get_route_delay_stats("ATL", "ORD", 202401, 202403, container=container) == []
    params = {p["name"]: p["value"] for p in container.calls[0][1]["parameters"]}
    assert (params["@start"], params["@end"]) == (202401, 202403)


@pytest.mark.parametrize(
    "args,message",
    [
        (("Atlanta", "ORD", 202401), "origin"),
        (("ATL", "KORD", 202401), "dest"),
        (("ATL", "ORD", "January"), "start_month"),
        (("ATL", "ORD", 202403, 202401), "after"),
    ],
)
def test_bad_arguments_raise(args, message):
    with pytest.raises(ValueError, match=message):
        get_route_delay_stats(*args, container=FakeContainer())


def fake_lookup(found):
    calls = []

    def lookup(origin, dest, start, end):
        calls.append((origin, dest))
        return [doc for doc in found if doc["id"].startswith(f"{origin}-{dest}-")]

    return lookup, calls


def doc(route_id, flights, completed, on_time, delay, cancelled=0):
    totals = {"flights": flights, "completed_flights": completed, "cancelled": cancelled,
              "on_time_rate": on_time, "avg_arr_delay_min": delay}  # fmt: skip
    return {"id": route_id, "month_key": int(route_id[-6:]), "totals": totals}


def test_city_with_several_airports_queries_each_pair_and_combines():
    found = [doc("SEA-JFK-202401", 186, 180, 0.80, 10.0, cancelled=6),
             doc("SEA-EWR-202401", 100, 100, 0.60, 30.0)]  # fmt: skip
    lookup, calls = fake_lookup(found)

    result = get_city_route_stats("Seattle", "New York", 202401, lookup=lookup)

    assert calls == [("SEA", "EWR"), ("SEA", "JFK"), ("SEA", "LGA")]
    assert result["dest_airports"] == ["EWR", "JFK", "LGA"]
    [combined] = result["combined_by_month"]
    assert combined["routes"] == ["SEA-EWR-202401", "SEA-JFK-202401"]
    assert combined["flights"] == 286
    assert combined["on_time_rate"] == round((180 * 0.8 + 100 * 0.6) / 280, 4)
    assert combined["avg_arr_delay_min"] == round((180 * 10 + 100 * 30) / 280, 1)
    assert combined["cancel_rate"] == round(6 / 286, 4)
    whole = result["whole_period"]  # one month, several airports: still one total to quote
    assert whole["flights"] == 286 and whole["months"] == [202401]
    assert [r["route"] for r in whole["by_route"]] == ["SEA-EWR", "SEA-JFK"]


def test_single_airport_pair_has_no_combined_total():
    lookup, calls = fake_lookup([doc("ATL-ORD-202401", 425, 413, 0.7724, 12.9)])
    result = get_city_route_stats("atl", "ORD", 202401, lookup=lookup)
    assert calls == [("ATL", "ORD")] and "combined_by_month" not in result


def test_same_airport_is_rejected():
    with pytest.raises(ValueError, match="same airport"):
        get_city_route_stats("ORD", "ORD", 202401, lookup=fake_lookup([])[0])


CAUSES = {"carrier": 600, "weather": 100, "nas": 200, "security": 0, "late_aircraft": 100}


def test_delay_causes_become_shares_and_hours_pass_through():
    loaded = {**doc("ATL-ORD-202401", 425, 413, 0.77, 12.9), "delay_causes_min": CAUSES,
              "best_departure_hours": [6, 7, 9]}  # fmt: skip
    lookup, _ = fake_lookup([loaded])

    [route] = get_city_route_stats("ATL", "ORD", 202401, lookup=lookup)["routes"]

    assert route["delay_causes_share"] == {"airline": 0.6, "weather": 0.1,
                                           "air_traffic_system": 0.2, "security": 0.0,
                                           "late_aircraft": 0.1}  # fmt: skip
    assert route["best_departure_hours"] == [6, 7, 9]
    assert "not_loaded" not in route


def test_missing_details_are_named_and_null_hours_are_not_missing():
    old = doc("ATL-ORD-202401", 425, 413, 0.77, 12.9)  # synced before vw_route_summary
    few = {**doc("ATL-ORD-202402", 5, 5, 1.0, 0.0), "best_departure_hours": None,
           "delay_causes_min": dict.fromkeys(CAUSES, 0)}  # fmt: skip
    lookup, _ = fake_lookup([old, few])

    first, second = get_city_route_stats("ATL", "ORD", 202401, 202402, lookup=lookup)["routes"]

    assert first["not_loaded"] == ["delay_causes_min", "best_departure_hours"]
    assert "not_loaded" not in second
    assert second["delay_causes_share"] == "no delay minutes in this period"


def test_city_total_adds_delay_minutes_before_taking_shares():
    jfk = {**doc("SEA-JFK-202401", 100, 100, 0.8, 10.0), "delay_causes_min": CAUSES}
    ewr = {**doc("SEA-EWR-202401", 100, 100, 0.6, 30.0),
           "delay_causes_min": {**dict.fromkeys(CAUSES, 0), "weather": 1000}}  # fmt: skip
    lookup, _ = fake_lookup([jfk, ewr])

    [combined] = get_city_route_stats("SEA", "New York", 202401, lookup=lookup)["combined_by_month"]

    assert combined["delay_causes_share"]["weather"] == round(1100 / 2000, 4)
    assert combined["delay_causes_share"]["airline"] == round(600 / 2000, 4)


def test_city_total_says_when_causes_are_not_loaded():
    found = [doc("SEA-JFK-202401", 100, 100, 0.8, 10.0), doc("SEA-EWR-202401", 100, 100, 0.6, 30.0)]
    lookup, _ = fake_lookup(found)
    [combined] = get_city_route_stats("SEA", "New York", 202401, lookup=lookup)["combined_by_month"]
    assert combined["delay_causes_share"] == "not loaded yet"


def test_several_months_come_with_whole_period_totals_per_route_and_airline():
    def month_doc(route_id, flights, completed, on_time, airlines):
        found = doc(route_id, flights, completed, on_time, 5.0)
        found["origin"], found["dest"] = route_id[:3], route_id[4:7]
        found["by_airline"] = [{"carrier_code": code, "flights": n, "completed_flights": n,
                                "on_time_rate": rate} for code, n, rate in airlines]  # fmt: skip
        return found

    lookup, _ = fake_lookup([
        month_doc("ORD-DCA-202401", 100, 100, 0.70, [("UA", 60, 0.75), ("YX", 40, 0.625)]),
        month_doc("ORD-DCA-202402", 50, 50, 0.90, [("UA", 50, 0.90)]),
        month_doc("MDW-DCA-202402", 20, 20, 0.50, [("WN", 20, 0.50)]),
    ])  # fmt: skip
    result = get_city_route_stats("Chicago", "DCA", 202401, 202402, lookup=lookup)

    whole = result["whole_period"]
    assert whole["period"] == "January–February 2024" and whole["months"] == [202401, 202402]
    assert whole["flights"] == 170
    assert whole["on_time_rate"] == round((70 + 45 + 10) / 170, 4)
    assert [(r["route"], r["flights"]) for r in whole["by_route"]] == [
        ("MDW-DCA", 20),
        ("ORD-DCA", 150),
    ]
    airlines = {a["carrier_code"]: a for a in whole["by_airline"]}
    assert airlines["UA"]["flights"] == 110
    assert airlines["UA"]["on_time_rate"] == round((60 * 0.75 + 50 * 0.9) / 110, 4)
    assert [a["carrier_code"] for a in whole["by_airline"]] == ["UA", "YX", "WN"]


def test_one_month_of_one_route_has_no_whole_period():
    lookup, _ = fake_lookup([doc("ATL-ORD-202401", 425, 413, 0.7724, 12.9)])
    assert "whole_period" not in get_city_route_stats("ATL", "ORD", 202401, lookup=lookup)
