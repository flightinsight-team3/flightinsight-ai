"""Data coverage read from Cosmos for the agent prompt, with fake containers. No network."""

import pytest

from app.agent.coverage import UNKNOWN, asrs_months, describe_months, load_coverage


class FakeMonths:
    """DISTINCT month_key across partitions; COUNT(1) within one month partition."""

    def __init__(self, counts):
        self.counts = counts

    def query_items(self, query, **options):
        if "DISTINCT" in query:
            return iter(self.counts)
        return iter([self.counts[options["partition_key"]]])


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
        route_container=routes, asrs_container=Broken(), network=lambda: "not configured"
    )
    assert coverage == {
        "routes": "January 2024 to February 2024 (202401-202402)",
        "asrs": UNKNOWN,
        "network": "not configured",
    }
