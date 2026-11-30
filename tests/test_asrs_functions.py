"""ASRS steps for Azure Functions (etl/asrs.py), with fakes for ASRS, Cosmos and Ollama."""

import csv
import io

import pytest

from etl import asrs
from etl.storage import LocalSink

GROUPS = ["", "Time", "Place", "Report 1", "Report 1"]
FIELDS = ["ACN", "Date", "Locale Reference", "Narrative", "Synopsis"]


def export(*reports: tuple[str, str]) -> bytes:
    """A minimal two-header ASRS CSV export; each report is (ACN, yyyymm)."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerows([GROUPS, FIELDS])
    for acn, month in reports:
        writer.writerow([acn, month, "ORD.Airport", f"Narrative {acn}.", f"Synopsis {acn}."])
    return out.getvalue().encode()


class FakeContainer:
    def __init__(self, existing=()):
        self.existing = {str(acn) for acn in existing}
        self.upserts, self.partitions = [], []

    def query_items(self, query, partition_key):
        self.partitions.append(partition_key)
        return iter(self.existing)

    def upsert_item(self, item):
        self.upserts.append(item)


class FakeEmbedder:
    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(texts)
        return [[0.0] * 768 for _ in texts]


def test_ingest_month_writes_the_raw_file_unchanged(tmp_path):
    raw = export(("1", "202401"), ("2", "202401"))
    result = asrs.ingest_month(202401, sink=LocalSink(tmp_path), raw=raw)

    assert (tmp_path / "raw/asrs/202401/asrs_202401.csv").read_bytes() == raw
    assert result["reports_parsed"] == 2 and result["rejected"] == {}
    assert result["reports_found"] is None  # no download happened


def test_ingest_month_rejects_a_file_that_is_not_an_export(tmp_path):
    with pytest.raises(ValueError, match="Missing ASRS columns"):
        asrs.ingest_month(202401, sink=LocalSink(tmp_path), raw=b"<html>error page</html>")


def embed(raw, container, embedder, batch_size):
    return asrs.embed_month(
        202401, batch_size, read=lambda path: raw, container=container, embedder=embedder
    )


def test_embed_month_skips_existing_reports_and_batches():
    raw = export(*[(str(n), "202401") for n in range(1, 41)], ("99", "202312"))
    container, embedder = FakeContainer(existing=["1", "2"]), FakeEmbedder()

    result = embed(raw, container, embedder, batch_size=20)

    expected = {"reports": 41, "already_embedded": 2, "embedded": 20, "remaining": 19}
    assert {k: result[k] for k in expected} == expected and result["done"] is False
    assert sorted(container.partitions) == [202312, 202401]  # one query per month present
    assert [len(c) for c in embedder.calls] == [16, 4]  # Ollama requests of up to 16 texts
    first = container.upserts[0]
    assert first["id"] == "3" and len(first["narrative_vector"]) == 768
    assert embedder.calls[0][0].startswith("search_document: ")


def test_embed_month_is_done_when_nothing_is_left():
    raw = export(("1", "202401"))
    result = embed(raw, FakeContainer(existing=["1"]), FakeEmbedder(), batch_size=100)
    assert result["embedded"] == 0 and result["done"] is True


def test_embed_month_reads_the_months_raw_path():
    paths = []
    asrs.embed_month(
        202402,
        read=lambda path: paths.append(path) or export(),
        container=FakeContainer(),
        embedder=FakeEmbedder(),
    )
    assert paths == ["asrs/202402/asrs_202402.csv"]


def test_batch_size_must_be_positive():
    with pytest.raises(ValueError, match="batch_size"):
        embed(export(), FakeContainer(), FakeEmbedder(), batch_size=-1)


def test_download_refuses_a_reversed_range():
    with pytest.raises(ValueError, match="after"):
        asrs.download(202403, 202401)


def test_hidden_fields_are_read_in_any_attribute_order():
    html = (
        '<input type="hidden" name="__VIEWSTATE" value="abc">'
        '<input value="x" name="__EVENTVALIDATION" type="hidden">'
        '<input type="text" name="search" value="ignored">'
    )
    assert asrs._hidden_fields(html) == {"__VIEWSTATE": "abc", "__EVENTVALIDATION": "x"}
