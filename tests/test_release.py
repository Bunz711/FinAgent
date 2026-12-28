from deploy.check_release import excluded
from evals.demo import TARGET, build


def test_snapshot_is_reproducible():
    assert TARGET.read_text(encoding="utf-8") == build()


def test_private_paths():
    assert all(excluded(name) for name in [
        ".env", ".env.dev", ".compose.env", "data/test.db", "analysis_logs/t.json",
        "docs/architecture/backend-study-day-2.md", "docs/architecture/phase-3-study.md",
        "docs/architecture/backend-walkthrough.md", "notes/demo.md"])
    assert not excluded(".env.example")


def test_bilingual_demo_offline():
    import pytest
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(offline=True, viewport={"width": 375, "height": 800})
        page.goto(TARGET.as_uri())
        assert "1.07×" in page.inner_text("#ratio")
        page.click("#switch")
        page.select_option("#sample", index=0)
        assert "未能覆盖" in page.inner_text("#ratio")
        assert "市盈率" in page.inner_text("#missing")
        assert page.get_attribute("#source", "href").endswith("#page=5")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_archive_commit_metadata(tmp_path, monkeypatch):
    from evals.baseline import source_commit
    assert source_commit(tmp_path) is None
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("PATH", "")
    assert source_commit(tmp_path) is None
