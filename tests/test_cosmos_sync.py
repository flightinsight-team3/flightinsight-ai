"""Unit tests for the Azure SQL -> Cosmos DB sync wiring (etl/cosmos_sync.py).

No real network, no real Azure: the SQL connection and the Cosmos client are both faked, so
these catch wiring bugs (wrong setting name, wrong auth, wrong query shape) without needing
credentials or a live subscription. A real connectivity check still needs the deployed
Function App or a locally `az login`'d account with the Cosmos DB Data Contributor role.

vw_route_summary already returns one row per route and month (see its own header comment and
cosmos/schemas/route_summary.schema.json), so these rows are already shaped like Cosmos
documents, just flat (totals_*, delay_*_min) and with two JSON-string columns.
"""

import json
from decimal import Decimal

from etl import cosmos_sync

COLUMNS = [
    "id", "route_key", "origin", "dest", "month_key", "distance_mi",
    "totals_flights", "totals_cancelled", "totals_diverted", "totals_on_time_rate",
    "totals_avg_arr_delay_min", "totals_p90_arr_delay_min", "totals_weather_delay_share",
    "delay_carrier_min", "delay_weather_min", "delay_nas_min", "delay_security_min",
    "delay_late_aircraft_min", "by_airline_json", "best_departure_hours_json",
]  # fmt: skip


def sql_row(**overrides):
    base = dict(
        id="JFK-LAX-202401", route_key=1, origin="JFK", dest="LAX", month_key=202401,
        distance_mi=2475,
        totals_flights=100, totals_cancelled=2, totals_diverted=1,
        totals_on_time_rate=Decimal("0.8"), totals_avg_arr_delay_min=Decimal("5.5"),
        totals_p90_arr_delay_min=Decimal("20.0"), totals_weather_delay_share=Decimal("0.1"),
        delay_carrier_min=120, delay_weather_min=30, delay_nas_min=15,
        delay_security_min=0, delay_late_aircraft_min=45,
        by_airline_json=json.dumps([{"carrier_code": "AA", "flights": 100}]),
        best_departure_hours_json="[6,7,21]",
    )  # fmt: skip
    base.update(overrides)
    return tuple(base[c] for c in COLUMNS)


class FakeCursor:
    def __init__(self, rows):
        self.description = [(c,) for c in COLUMNS]
        self._rows = rows

    def execute(self, query):
        self.last_query = query

    def fetchall(self):
        return self._rows


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def test_fetch_sql_rows_uses_the_shared_sql_connection(monkeypatch):
    cursor = FakeCursor([sql_row()])
    monkeypatch.setattr(
        cosmos_sync, "sql_connection", lambda database="prod": FakeConnection(cursor)
    )

    rows = cosmos_sync.fetch_sql_rows()

    assert rows == [dict(zip(COLUMNS, sql_row(), strict=True))]
    assert "vw_route_summary" in cursor.last_query


def test_fetch_sql_rows_passes_the_database_through(monkeypatch):
    cursor = FakeCursor([sql_row()])
    seen = {}

    def fake_sql_connection(database="prod"):
        seen["database"] = database
        return FakeConnection(cursor)

    monkeypatch.setattr(cosmos_sync, "sql_connection", fake_sql_connection)

    cosmos_sync.fetch_sql_rows("dev")

    assert seen["database"] == "dev"


def test_build_cosmos_document_maps_flat_columns_to_nested_shape():
    row = dict(zip(COLUMNS, sql_row(), strict=True))

    document = cosmos_sync.build_cosmos_document(row)

    assert document["id"] == "JFK-LAX-202401"
    assert document["totals"] == {
        "flights": 100, "cancelled": 2, "diverted": 1,
        "on_time_rate": 0.8, "avg_arr_delay_min": 5.5,
        "p90_arr_delay_min": 20.0, "weather_delay_share": 0.1,
    }  # fmt: skip
    rate_fields = ("on_time_rate", "avg_arr_delay_min", "p90_arr_delay_min", "weather_delay_share")
    assert all(isinstance(document["totals"][f], float) for f in rate_fields)
    assert document["delay_causes_min"] == {
        "carrier": 120, "weather": 30, "nas": 15, "security": 0, "late_aircraft": 45,
    }
    assert document["by_airline"] == [{"carrier_code": "AA", "flights": 100}]
    assert document["best_departure_hours"] == [6, 7, 21]


def test_build_cosmos_document_keeps_null_best_departure_hours_as_null_not_missing():
    row = dict(zip(COLUMNS, sql_row(best_departure_hours_json=None), strict=True))

    document = cosmos_sync.build_cosmos_document(row)

    # The key must stay present with a null value (too few flights), not be left out
    # (which the agent reads as "not synced yet" -- see app/tools/stats.py NOT_LOADED).
    assert "best_departure_hours" in document
    assert document["best_departure_hours"] is None


def test_build_cosmos_document_defaults_missing_by_airline_json_to_empty_list():
    row = dict(zip(COLUMNS, sql_row(by_airline_json=None), strict=True))

    document = cosmos_sync.build_cosmos_document(row)

    assert document["by_airline"] == []


def test_get_cosmos_container_reads_managed_identity_settings_not_a_key(monkeypatch):
    monkeypatch.setenv("COSMOS_NOSQL_ENDPOINT", "https://example-cosmos.documents.azure.com:443/")
    monkeypatch.setenv("COSMOS_NOSQL_DATABASE", "flightinsight")

    created = {}

    class FakeCredential:
        pass

    class FakeContainer:
        pass

    class FakeDatabase:
        def get_container_client(self, name):
            created["container"] = name
            return FakeContainer()

    class FakeCosmosClient:
        def __init__(self, endpoint, credential):
            created["endpoint"] = endpoint
            created["credential"] = credential

        def get_database_client(self, name):
            created["database"] = name
            return FakeDatabase()

    monkeypatch.setattr("azure.identity.DefaultAzureCredential", FakeCredential)
    monkeypatch.setattr("azure.cosmos.CosmosClient", FakeCosmosClient)

    container = cosmos_sync.get_cosmos_container()

    assert isinstance(container, FakeContainer)
    assert created["endpoint"] == "https://example-cosmos.documents.azure.com:443/"
    assert isinstance(created["credential"], FakeCredential)  # not a hardcoded key string
    assert created["database"] == "flightinsight"
    assert created["container"] == "route_summaries"


def test_sync_routes_to_cosmos_upserts_one_document_per_row(monkeypatch):
    rows = [sql_row(), sql_row(id="SEA-ORD-202401", origin="SEA", dest="ORD")]
    cursor = FakeCursor(rows)
    monkeypatch.setattr(
        cosmos_sync, "sql_connection", lambda database="prod": FakeConnection(cursor)
    )

    upserted = []

    class FakeContainer:
        def upsert_item(self, body):
            upserted.append(body)

    monkeypatch.setattr(cosmos_sync, "get_cosmos_container", lambda: FakeContainer())

    result = cosmos_sync.sync_routes_to_cosmos()

    assert result == {"sql_rows": 2, "documents_synced": 2, "documents_failed": 0}
    assert [d["id"] for d in upserted] == ["JFK-LAX-202401", "SEA-ORD-202401"]


def test_sync_routes_to_cosmos_counts_upsert_failures_instead_of_raising(monkeypatch):
    cursor = FakeCursor([sql_row(), sql_row(id="SEA-ORD-202401", dest="ORD")])
    monkeypatch.setattr(
        cosmos_sync, "sql_connection", lambda database="prod": FakeConnection(cursor)
    )

    class FailingContainer:
        def upsert_item(self, body):
            if body["dest"] == "ORD":
                raise RuntimeError("boom")

    monkeypatch.setattr(cosmos_sync, "get_cosmos_container", lambda: FailingContainer())

    try:
        cosmos_sync.sync_routes_to_cosmos()
    except RuntimeError as exc:
        assert "1 documents" in str(exc)
    else:
        raise AssertionError("expected RuntimeError when a document fails to sync")
