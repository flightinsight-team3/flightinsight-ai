# Azure SQL to Cosmos DB NoSQL synchronization.
import json
from decimal import Decimal

from etl.common import setting, sql_connection


def get_cosmos_container():
    """Connect to the existing route_summaries container with the app's managed identity
    (or your `az login` locally, if your account has the Cosmos DB Built-in Data Contributor
    role — see infra/nosql.bicep `dataContributorPrincipalIds`)."""
    from azure.cosmos import CosmosClient
    from azure.identity import DefaultAzureCredential

    client = CosmosClient(setting("COSMOS_NOSQL_ENDPOINT"), credential=DefaultAzureCredential())
    database = client.get_database_client(setting("COSMOS_NOSQL_DATABASE"))

    return database.get_container_client("route_summaries")


def fetch_sql_rows(database: str = "prod"):
    # vw_route_summary is already one row per route and month (prod flightinsight, or dev
    # flightinsight-dev), shaped for route_summaries documents: see its own header comment
    # and cosmos/schemas/route_summary.schema.json.

    query = "SELECT * FROM dbo.vw_route_summary"

    with sql_connection(database) as connection:
        cursor = connection.cursor()
        cursor.execute(query)

        column_names = [column[0] for column in cursor.description]

        results = cursor.fetchall()

        rows = [dict(zip(column_names, row, strict=True)) for row in results]

    return rows


def _as_float(value):
    return float(value) if isinstance(value, Decimal) else value


def build_cosmos_document(row: dict) -> dict:
    # One vw_route_summary row is already one Cosmos document; reshape its flat
    # totals_*/delay_*_min columns and its two JSON-string columns into the nested
    # totals/delay_causes_min/by_airline/best_departure_hours the schema expects.

    by_airline_json = row["by_airline_json"]
    best_departure_hours_json = row["best_departure_hours_json"]

    return {
        "id": row["id"],
        "route_key": row["route_key"],
        "origin": row["origin"],
        "dest": row["dest"],
        "month_key": row["month_key"],
        "distance_mi": row["distance_mi"],
        "totals": {
            "flights": row["totals_flights"],
            "cancelled": row["totals_cancelled"],
            "diverted": row["totals_diverted"],
            "on_time_rate": _as_float(row["totals_on_time_rate"]),
            "avg_arr_delay_min": _as_float(row["totals_avg_arr_delay_min"]),
            "p90_arr_delay_min": _as_float(row["totals_p90_arr_delay_min"]),
            "weather_delay_share": _as_float(row["totals_weather_delay_share"]),
        },
        "delay_causes_min": {
            "carrier": row["delay_carrier_min"],
            "weather": row["delay_weather_min"],
            "nas": row["delay_nas_min"],
            "security": row["delay_security_min"],
            "late_aircraft": row["delay_late_aircraft_min"],
        },
        "by_airline": json.loads(by_airline_json) if by_airline_json else [],
        # None means too few flights that month to rank departure hours, not "not synced yet" --
        # the key must still be present so the agent can tell the two cases apart.
        "best_departure_hours": (
            json.loads(best_departure_hours_json) if best_departure_hours_json else None
        ),
    }


def build_cosmos_documents(sql_rows):
    return [build_cosmos_document(row) for row in sql_rows]


def sync_routes_to_cosmos(database: str = "prod"):
    # Synchronize route summaries from Azure SQL (prod or dev) to Cosmos DB.

    print(f"Fetching data from Azure SQL ({database})...")
    sql_rows = fetch_sql_rows(database)

    print("SQL rows fetched:", len(sql_rows))

    documents = build_cosmos_documents(sql_rows)

    print("JSON documents generated:", len(documents))

    if not documents:
        raise ValueError("No documents generated; refusing to sync.")

    container = get_cosmos_container()

    success = 0
    failed = 0

    for document in documents:
        try:
            container.upsert_item(body=document)
            success += 1
        except Exception as error:
            failed += 1
            print(f"Failed to sync {document['id']}: {error}")

    print(f"Sync complete! Success: {success}, Failed: {failed}")

    if failed:
        raise RuntimeError(f"Cosmos sync failed for {failed} documents")

    return {
        "sql_rows": len(sql_rows),
        "documents_synced": success,
        "documents_failed": failed,
    }
