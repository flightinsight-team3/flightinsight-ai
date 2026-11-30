"""get_delay_breakdown aggregation and validation, with a fake container. No network."""

import pytest

from app.tools.delay_breakdown import get_delay_breakdown


def stats(flights, completed, on_time, delay, cancelled=0, code=None):
    s = {"flights": flights, "completed_flights": completed, "cancelled": cancelled,
         "on_time_rate": on_time, "avg_arr_delay_min": delay}  # fmt: skip
    return {**s, "carrier_code": code} if code else s


DOCS = [
    {"origin": "ATL", "dest": "ORD", "month_key": 202401,
     "totals": stats(300, 300, 0.8, 10.0, cancelled=0),
     "by_airline": [stats(200, 200, 0.9, 5.0, code="DL"), stats(100, 100, 0.6, 20.0, code="F9")]},
    {"origin": "ATL", "dest": "SEA", "month_key": 202402,
     "totals": stats(100, 90, 0.5, 40.0, cancelled=10),
     "by_airline": [stats(100, 90, 0.5, 40.0, cancelled=10, code="DL")]},
    {"origin": "ORD", "dest": "ATL", "month_key": 202401,
     "totals": stats(50, 50, 0.7, 15.0), "by_airline": [stats(50, 50, 0.7, 15.0, code="UA")]},
]  # fmt: skip


class FakeContainer:
    def __init__(self, docs=DOCS):
        self.docs, self.calls = docs, []

    def query_items(self, query, **options):
        self.calls.append((query, options))
        params = {p["name"]: p["value"] for p in options["parameters"]}
        return iter(d for d in self.docs if params["@start"] <= d["month_key"] <= params["@end"])


def breakdown(by, start=202401, end=202402, **kw):
    kw.setdefault("min_flights", 1)
    return get_delay_breakdown(by, start, end, container=FakeContainer(), **kw)


def test_airlines_are_flight_weighted_and_named():
    result = breakdown("airline")
    rows = {r["code"]: r for r in result["ranking"]}

    # DL: 200 completed at 5.0 min + 90 completed at 40.0 min
    assert rows["DL"]["avg_arr_delay_min"] == round((200 * 5 + 90 * 40) / 290, 1)
    assert rows["DL"]["on_time_rate"] == round((200 * 0.9 + 90 * 0.5) / 290, 4)
    assert rows["DL"]["cancel_rate"] == round(10 / 300, 4)
    assert rows["DL"]["name"] == "Delta Air Lines"
    assert result["months"] == [202401, 202402]
    assert [r["code"] for r in result["ranking"]] == ["F9", "DL", "UA"]  # worst delay first


def test_airports_by_origin_with_best_on_time_first():
    result = breakdown("origin", metric="on_time_rate", order="best")
    assert [r["code"] for r in result["ranking"]] == ["ATL", "ORD"]
    assert result["ranking"][0]["name"] == "Hartsfield-Jackson Atlanta, Atlanta"
    assert result["ranking"][0]["flights"] == 400


def test_worst_on_time_rate_is_lowest_first():
    result = breakdown("dest", metric="on_time_rate", order="worst")
    assert [r["code"] for r in result["ranking"]] == ["SEA", "ATL", "ORD"]


def test_small_groups_are_left_out_and_top_n_applies():
    result = breakdown("airline", min_flights=100, top_n=1)
    assert result["groups_compared"] == 2  # UA has 50 flights
    assert [r["code"] for r in result["ranking"]] == ["F9"]


def test_month_filter_is_a_parameter():
    container = FakeContainer()
    get_delay_breakdown("airline", "2024-01", container=container, min_flights=1)
    query, options = container.calls[0]
    assert "202401" not in query
    assert options["enable_cross_partition_query"] is True
    assert {p["name"]: p["value"] for p in options["parameters"]} == {
        "@start": 202401,
        "@end": 202401,
    }


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"by": "route"}, "by must be"),
        ({"by": "airline", "metric": "delay"}, "metric must be"),
        ({"by": "airline", "order": "top"}, "order must be"),
        ({"by": "airline", "top_n": 0}, "top_n"),
        ({"by": "airline", "start_month": 202403, "end_month": 202401}, "after"),
    ],
)
def test_bad_arguments_raise(kwargs, message):
    kwargs.setdefault("start_month", 202401)
    with pytest.raises(ValueError, match=message):
        get_delay_breakdown(container=FakeContainer(), **kwargs)
