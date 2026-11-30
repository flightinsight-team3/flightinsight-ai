"""The Function App must import: one broken import in any etl module takes every endpoint
down after the automatic deploy, and no other test imports function_app."""

import pytest

pytest.importorskip("azure.functions")


def test_function_app_imports_and_registers_every_endpoint():
    import function_app

    routes = {fn.get_trigger().route for fn in function_app.app.get_functions()}
    assert {"bts/ingest", "airports/ingest", "noaa/ingest", "asrs/ingest", "asrs/embed",
            "graph/load", "cosmos/sync"} <= routes  # fmt: skip


def test_run_cli_knows_asrs():
    from etl.run import SOURCES

    assert "asrs" in SOURCES
