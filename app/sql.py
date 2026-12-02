"""Azure SQL connection for the app (read-only lookups such as dbo.fn_flight_status).

Signs in with Microsoft Entra ID, so no password is stored: on a laptop the `az login` account,
in Azure the app's managed identity (DefaultAzureCredential picks whichever is there). The
account needs a database user with db_datareader.

Settings (.env): SQL_SERVER (e.g. myserver.database.windows.net) and SQL_DATABASE (default
flightinsight). SQL_CONNECTION_STRING, the Function App's ODBC string, is used instead when it
is set. Needs the Microsoft ODBC Driver 18 for SQL Server.

The database is serverless and pauses when idle; the first query after a pause waits about a
minute while it wakes up, hence the long login timeout.
"""

from __future__ import annotations

import os
import struct
from datetime import date, datetime, time
from decimal import Decimal

DRIVER = "ODBC Driver 18 for SQL Server"
DEFAULT_DATABASE = "flightinsight"
LOGIN_TIMEOUT = 90  # seconds; covers the wake-up of a paused serverless database
SQL_COPT_SS_ACCESS_TOKEN = 1256  # pyodbc attribute that passes an Entra ID access token
TOKEN_SCOPE = "https://database.windows.net/.default"


def sql_settings() -> dict | None:
    """{"connection_string"} or {"server", "database"}; None when SQL is not configured."""
    from app.settings import load_dotenv

    load_dotenv()
    if os.getenv("SQL_CONNECTION_STRING"):
        return {"connection_string": os.environ["SQL_CONNECTION_STRING"]}
    if os.getenv("SQL_SERVER"):
        return {
            "server": os.environ["SQL_SERVER"],
            "database": os.getenv("SQL_DATABASE") or DEFAULT_DATABASE,
        }
    return None


def connection_string(settings: dict) -> str:
    if "connection_string" in settings:
        return settings["connection_string"]
    return (
        f"Driver={{{DRIVER}}};Server=tcp:{settings['server']},1433;"
        f"Database={settings['database']};Encrypt=yes;TrustServerCertificate=no;"
        f"Connection Timeout={LOGIN_TIMEOUT};"
    )


def access_token(credential=None) -> bytes:
    """Entra ID token in the length-prefixed UTF-16 form the ODBC driver expects."""
    if credential is None:
        from azure.identity import DefaultAzureCredential

        credential = DefaultAzureCredential()
    token = credential.get_token(TOKEN_SCOPE).token.encode("utf-16-le")
    return struct.pack(f"<I{len(token)}s", len(token), token)


def connect(settings: dict | None = None):
    """A new connection for read-only queries. Close it when done so the database can pause."""
    settings = settings or sql_settings()
    if settings is None:
        raise RuntimeError("Azure SQL is not configured (set SQL_SERVER in .env).")
    try:
        import pyodbc
    except ImportError as e:  # pyodbc needs unixODBC and the SQL Server driver on a Mac
        raise RuntimeError(
            f"pyodbc cannot load ({e}). Install unixodbc and msodbcsql18 (see app/README.md)."
        ) from e
    if "connection_string" in settings:
        return pyodbc.connect(settings["connection_string"], timeout=LOGIN_TIMEOUT)
    return pyodbc.connect(
        connection_string(settings),
        attrs_before={SQL_COPT_SS_ACCESS_TOKEN: access_token()},
        timeout=LOGIN_TIMEOUT,
    )


def fetch_rows(query: str, *params, opener=None) -> list[dict]:
    """Run one parameterized query on a new connection; rows as dicts of JSON-friendly values.
    opener: returns a connection (default connect(); tests pass a fake)."""
    connection = (opener or connect)()
    try:
        cursor = connection.cursor()
        cursor.execute(query, *params)
        columns = [column[0] for column in cursor.description]
        return [
            {name: plain(value) for name, value in zip(columns, row, strict=True)}
            for row in cursor.fetchall()
        ]
    finally:
        connection.close()


def plain(value):
    """SQL types -> JSON-friendly values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return value
