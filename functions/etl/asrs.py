"""DS04 · NASA ASRS safety reports: download a month, then embed it into Cosmos DB.

Two steps, both called by ADF through Azure Functions (and from scripts/ on a laptop):

    ingest_month(month_key, sink)   download one month from ASRS Database Online
                                    → raw/asrs/<yyyymm>/asrs_<yyyymm>.csv           (network)
    embed_month(month_key)          read that CSV, embed the reports that are not in Cosmos
                                    yet with Ollama, upsert them into asrs_reports  (one batch)

embed_month handles at most ASRS_EMBED_BATCH reports per call (default 100, about a minute on
a CPU) so each call stays under the ADF Azure Function activity limit. It returns
{"remaining": n, "done": bool}; ADF calls it again until done is true. Re-running is safe:
reports already in Cosmos are skipped.

ASRS Database Online has no API, only an ASP.NET query wizard. download() replays the clicks:
start a query, filter by Date of Incident, set the months, run the search, export CSV. If NASA
changes the wizard, the error names the step that failed.

The embedding model must stay the one that embedded the existing reports (nomic-embed-text,
768 dimensions), or new and old vectors are not comparable. See etl/embeddings.py.
"""

from __future__ import annotations

import calendar
import os
import re
import tempfile
from pathlib import Path

from etl.asrs_parse import ParseResult, embedding_text, parse_export
from etl.common import parse_month_key, setting
from etl.config import RAW_CONTAINER
from etl.storage import LOCAL_ROOT, LakeSink, Sink

SOURCE = "asrs"
COSMOS_CONTAINER = "asrs_reports"
DEFAULT_BATCH = 100  # reports per embed_month call
OLLAMA_BATCH = 16  # texts per Ollama request

BASE = "https://dbol1-prod.arc.nasa.gov/ASRSPublicQueryWizard/"
EXPORT_LIMIT = 10_000  # the wizard exports at most this many reports per query
USER_AGENT = "flightinsight-ai ASRS export (course project)"
HIDDEN_INPUT = re.compile(r"<input[^>]*>", re.I)
ATTRIBUTE = re.compile(r'(\w+)="([^"]*)"')
RESULT_COUNT = re.compile(r"returned\s+([\d,]+)\s+ACNs", re.I)
# Image buttons in the wizard are submitted as name.x / name.y click coordinates.
ADD_DATE_FILTER = {"2.x": "5", "2.y": "5"}
SAVE_DATES = {"SaveButton.x": "5", "SaveButton.y": "5"}
RUN_SEARCH = {"_ctl6.x": "5", "_ctl6.y": "5"}
DATE_POPUP = "QueryWizard_DatePopup.aspx?statementId=2&statementType=Filter"


class WizardError(RuntimeError):
    """ASRS Database Online did not respond as expected; the message names the step."""


# ── download ────────────────────────────────────────────────────────────────────────────


def raw_path(month_key: int) -> str:
    return f"{SOURCE}/{month_key}/asrs_{month_key}.csv"


def download(start_month: int, end_month: int | None = None, session=None) -> tuple[bytes, int]:
    """CSV export of every report with a Date of Incident in [start_month, end_month], and the
    number of reports ASRS says it found."""
    import requests

    start = parse_month_key(start_month)
    end = parse_month_key(end_month) if end_month else start
    if start > end:
        raise ValueError(f"start month {start} is after end month {end}")
    http = session or requests.Session()
    http.headers["User-Agent"] = USER_AGENT

    def step(name, call):
        try:
            return call()
        except requests.RequestException as exc:
            raise WizardError(f"ASRS step '{name}' failed: {exc}") from exc

    dates = {
        "DropDownList1": str(start // 100),
        "DropDownList2": calendar.month_name[start % 100],
        "DropDownList3": str(end // 100),
        "DropDownList4": calendar.month_name[end % 100],
        **SAVE_DATES,
    }
    step("start a new query", lambda: _get(http, "QueryWizard_StartNewQuery.aspx"))
    step(
        "add the Date of Incident filter",
        lambda: _post(http, "QueryWizard_Filter.aspx", ADD_DATE_FILTER),
    )
    step("set the months", lambda: _post(http, DATE_POPUP, dates))
    results = step("run the search", lambda: _post(http, "QueryWizard_Filter.aspx", RUN_SEARCH))

    count = RESULT_COUNT.search(results)
    if count is None:
        raise WizardError(
            "Search ran but the result count was not found; the wizard may have changed."
        )
    total = int(count.group(1).replace(",", ""))
    if total > EXPORT_LIMIT:
        raise ValueError(
            f"{total:,} reports is more than the {EXPORT_LIMIT:,} ASRS exports; split the range"
        )
    csv = step(
        "export CSV", lambda: _get(http, "QueryWizard_ExportExcel.aspx?ExportType=CSV", raw=True)
    )
    if b"ACN" not in csv[:2000]:
        raise WizardError(
            "The export is not an ASRS CSV (no ACN column); the wizard may have changed."
        )
    return csv, total


def _get(http, page: str, raw: bool = False):
    response = http.get(BASE + page, timeout=300)
    response.raise_for_status()
    return response.content if raw else response.text


def _post(http, page: str, fields: dict) -> str:
    """Load an ASP.NET page and post it back with its hidden state plus our fields."""
    response = http.post(
        BASE + page, data={**_hidden_fields(_get(http, page)), **fields}, timeout=120
    )
    response.raise_for_status()
    return response.text


def _hidden_fields(html: str) -> dict[str, str]:
    """__VIEWSTATE and the other hidden inputs ASP.NET needs on every post-back."""
    fields = {}
    for tag in HIDDEN_INPUT.findall(html):
        attrs = {k.lower(): v for k, v in ATTRIBUTE.findall(tag)}
        if attrs.get("type", "").lower() == "hidden" and "name" in attrs:
            fields[attrs["name"]] = attrs.get("value", "")
    return fields


def parse_bytes(raw: bytes) -> ParseResult:
    """parse_export for CSV bytes (the parser reads a file)."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "asrs.csv"
        path.write_bytes(raw)
        return parse_export(path)


def ingest_month(month_key: int, sink: Sink | None = None, raw: bytes | None = None) -> dict:
    """Download one month (or use `raw`) and write it unchanged to raw/asrs/<yyyymm>/."""
    month_key = parse_month_key(month_key)
    reported = None
    if raw is None:
        raw, reported = download(month_key)
    result = parse_bytes(raw)  # fails early if the file is not an ASRS export
    where = (sink or LakeSink()).write_bytes(RAW_CONTAINER, raw_path(month_key), raw)
    return {
        "source": SOURCE,
        "month_key": month_key,
        "raw": where,
        "reports_found": reported,
        "reports_parsed": len(result.documents),
        "rejected": dict(result.rejected),
    }


# ── embed ───────────────────────────────────────────────────────────────────────────────


def read_from_lake(path: str) -> bytes:
    from etl.common import lake_client

    file_system = lake_client().get_file_system_client(RAW_CONTAINER)
    return file_system.get_file_client(path).download_file().readall()


def read_from_local(path: str) -> bytes:
    return (LOCAL_ROOT / RAW_CONTAINER / path).read_bytes()


def asrs_container():
    """asrs_reports with the Function App's managed identity (or `az login` locally)."""
    from azure.cosmos import CosmosClient
    from azure.identity import DefaultAzureCredential

    client = CosmosClient(setting("COSMOS_NOSQL_ENDPOINT"), credential=DefaultAzureCredential())
    database = client.get_database_client(os.getenv("COSMOS_NOSQL_DATABASE") or "flightinsight")
    return database.get_container_client(COSMOS_CONTAINER)


def embed_month(
    month_key: int,
    batch_size: int | None = None,
    *,
    read=read_from_lake,
    container=None,
    embedder=None,
) -> dict:
    """Embed up to batch_size reports of the month's raw file that are not in Cosmos yet."""
    month_key = parse_month_key(month_key)
    batch_size = batch_size or int(os.getenv("ASRS_EMBED_BATCH") or DEFAULT_BATCH)
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, got {batch_size}")
    documents = parse_bytes(read(raw_path(month_key))).documents
    if container is None:
        container = asrs_container()
    if embedder is None:
        from etl.embeddings import OllamaEmbedder

        embedder = OllamaEmbedder()

    existing = _existing_ids(container, {doc["month_key"] for doc in documents})
    todo = [doc for doc in documents if doc["id"] not in existing]
    batch = todo[:batch_size]
    for start in range(0, len(batch), OLLAMA_BATCH):
        chunk = batch[start : start + OLLAMA_BATCH]
        vectors = embedder.embed([embedding_text(doc) for doc in chunk])
        for doc, vector in zip(chunk, vectors, strict=True):
            container.upsert_item({**doc, "narrative_vector": vector})
    remaining = len(todo) - len(batch)
    return {
        "source": SOURCE,
        "month_key": month_key,
        "reports": len(documents),
        "already_embedded": len(documents) - len(todo),
        "embedded": len(batch),
        "remaining": remaining,
        "done": remaining == 0,
    }


def _existing_ids(container, months: set[int]) -> set[str]:
    """IDs already in Cosmos, one single-partition query per month (month_key is the key)."""
    ids: set[str] = set()
    for month in months:
        query = "SELECT VALUE c.id FROM c"
        ids.update(container.query_items(query, partition_key=month))
    return ids
