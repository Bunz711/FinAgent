from datetime import date

import pytest

from src.data_fetcher.period import restrict_period
from src.graph.tools import search_filing_tool, source_data_context
from src.models.working_memory import WorkingMemory
from src.storage import filings
from src.storage.retrieval import MODES, search
from tests import test_postgres as fixtures
from tests.test_filings import REPORT
from tests.test_postgres import browser, sign_in

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


@pytest.fixture
def library(pg, monkeypatch):
    monkeypatch.setattr(filings, "extract", lambda data: ["公司治理", "", data.decode()])
    for n, day in enumerate([date(2025, 4, 1), date(2025, 5, 1), None], 1):
        filings.ingest(pg, f"营业收入 2024年 版本{n}".encode(),
                       **dict(REPORT, revision=n, disclosed_on=day, source_url=f"https://example.org/{n}.pdf"))
    filings.ingest(pg, "营业收入 其他公司".encode(), **dict(REPORT, code="000333"))
    return pg


@pytest.mark.parametrize("mode", MODES)
def test_version_cutoff_and_page(library, mode):
    def get(day):
        return search(library, ["600519"], 2024, "营业收入", as_of=day, mode=mode)
    assert get(date(2025, 3, 31)) == []
    a = get(date(2025, 4, 1))
    assert len(a) == 1 and a[0]["citation"] == "https://example.org/1.pdf#page=3"
    assert "版本1" in a[0]["excerpt"]
    assert get(date(2025, 5, 1))[0]["revision"] == 2
    assert get(None)[0]["revision"] == 3
    assert search(library, ["600519"], 2023, "营业收入", mode=mode) == []
    assert search(library, ["600519"], 2024, "火星探索", mode=mode) == []


def test_vector_expansion_and_diversity(library):
    args = (library, ["600519", "000333"], 2024, "营收")
    assert not search(*args, mode="fulltext")
    assert {p["code"] for p in search(*args, limit=2)} == {"600519", "000333"}


def test_search_session_and_tool_scope(library, members):
    pw, (alice, _) = members
    path = "/api/v1/filings/search"
    body = dict(codes=["600519"], query="营收", report_year=2024, as_of="2025-04-30")
    with browser() as client:
        assert client.post(path, json=body).status_code == 401
        sign_in(client, alice.username, pw)
        assert client.post(path, json=body).json()["results"][0]["revision"] == 1
        assert client.post(path, json=dict(body, codes=["wrong"])).status_code == 422
    wm = WorkingMemory()
    wm.extracted_data.stock_code = "600519"
    wm.extracted_data.fiscal_year = "2024"
    with source_data_context({}, restrict_period(wm, "2024").extracted_data):
        results = search_filing_tool.invoke({"query": "营收"})["results"]
        assert len(results) == 1 and results[0]["code"] == "600519" and results[0]["revision"] == 2
    assert "error" in search_filing_tool.invoke({"query": "营收"})
