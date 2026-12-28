from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from sqlalchemy import text

from src.storage import filings
from tests import test_postgres as fixtures

cluster, pg = fixtures.cluster, fixtures.pg
REPORT = dict(code="600519", report_year=2024, kind="annual", revision=1,
              source_url="https://example.org/a.pdf", disclosed_on=date(2025, 4, 1))


def test_concurrent_ingest_and_versions(pg, monkeypatch):
    monkeypatch.setattr(filings, "extract", lambda data: ["first", "", data.decode()])
    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(lambda _: filings.ingest(pg, b"original", **REPORT), range(8)))
    assert len(set(ids)) == 1
    with pytest.raises(ValueError):
        filings.ingest(pg, b"changed", **REPORT)
    with pytest.raises(ValueError):
        filings.ingest(pg, b"original", **dict(REPORT, disclosed_on=None))
    newer = filings.ingest(pg, b"changed", **dict(REPORT, revision=2))
    assert newer != ids[0]
    with pg.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM filing_pages")) == 6
        assert db.scalar(text("SELECT body FROM filing_pages WHERE filing_id=:id AND page=3"),
                         dict(id=ids[0])) == "original"


def test_no_text_no_record(pg, monkeypatch):
    monkeypatch.setattr(filings, "extract", lambda data: ["", "  "])
    with pytest.raises(ValueError, match="OCR"):
        filings.ingest(pg, b"scan", **REPORT)
    with pg.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM filings")) == 0
