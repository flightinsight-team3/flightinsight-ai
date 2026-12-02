"""Data coverage read from Cosmos for the agent prompt, with fake containers. No network."""

import pytest

from app.agent.coverage import (
    UNKNOWN,
    asrs_months,
    describe_months,
    load_coverage,
    route_details,
)


class FakeMonths:
    """DISTINCT month_key across partitions; COUNT(1) within one month partition."""

    def __init__(self, counts):
        self.counts = counts

    def query_items(self, query, **options):
        if "DISTINCT" in query:
            return iter(self.counts)
        if "WHERE" in query:  # route_details: nothing synced from vw_route_summary yet
            return iter([0 if "IS_" in query else sum(self.counts.values())])
        return iter([self.counts[options["partition_key"]]])


class FakeDetails:
    def __init__(self, total, causes, hours):
        self.answers = {"true": total, "delay_causes_min": causes, "best_departure_hours": hours}

    def query_items(self, query, **options):
        assert options.get("enable_cross_partition_query")
        return iter([next(v for k, v in self.answers.items() if k in query)])


class Broken:
    def query_items(self, query, **options):
        raise ConnectionError("no network")


@pytest.mark.parametrize(
    "months,expected",
    [
        ([], "none loaded"),
        ([202401], "January 2024 only (202401)"),
        ([202401, 202402], "January 2024 to February 2024 (202401-202402)"),
        ([202312, 202401], "December 2023 to January 2024 (202312-202401)"),
        ([202401, 202403], "January 2024 (202401), March 2024 (202403)"),
    ],
)
def test_describe_months(months, expected):
    assert describe_months(months) == expected


def test_asrs_months_drop_stray_reports():
    container = FakeMonths({202401: 412, 202402: 377, 202403: 498, 202312: 2})
    assert asrs_months(container) == [202401, 202402, 202403]


def test_load_coverage_survives_an_unreachable_source():
    routes = FakeMonths({202402: 1, 202401: 1})
    coverage = load_coverage(
        route_container=routes,
        asrs_container=Broken(),
        network=lambda: "not configured",
        flights=lambda: "not configured",
    )
    assert coverage == {
        "routes": "January 2024 to February 2024 (202401-202402)",
        "route_details": "not loaded yet",
        "asrs": UNKNOWN,
        "network": "not configured",
        "flights": "not configured",
    }


@pytest.mark.parametrize(
    "counts,expected",
    [
        ((1650, 0, 0), "not loaded yet"),
        ((1650, 1650, 1650), "loaded"),
        ((1650, 828, 828), "delay causes in 828 of 1650 route-months, best departure hours in 828"),
    ],
)
def test_route_details(counts, expected):
    assert route_details(FakeDetails(*counts)) == expected


def test_flight_status_never_connects(monkeypatch):
    from app.agent import coverage

    monkeypatch.setattr("app.sql.sql_settings", lambda: None)
    assert coverage.flight_status() == "not configured"
    monkeypatch.setattr("app.sql.sql_settings", lambda: {"server": "s", "database": "d"})
    assert coverage.flight_status().startswith("available")
