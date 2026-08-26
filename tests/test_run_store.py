"""
分析历史持久化（run_store）测试。

验证 save/list/get/delete 完整往返，以及 DB 文件隔离（不污染真实 data/）。
"""
from __future__ import annotations

import pytest

from tests.test_pipeline_smoke import _make_wm_with_data


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """每个测试独立 SQLite 文件。"""
    import src.utils.run_store as store
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "test_history.db")
    yield store


class TestRunStore:
    def test_save_and_list(self, _isolated_db):
        wm = _make_wm_with_data()
        wm.metadata.run_id = "abc123"
        run_id = _isolated_db.save_run(wm, report_md="# 测试报告")

        assert run_id == "abc123"
        runs = _isolated_db.list_runs()
        assert len(runs) == 1
        assert runs[0]["run_id"] == "abc123"
        assert runs[0]["stock_code"] == "600519"
        assert runs[0]["company_name"] == "贵州茅台"
        assert "report_md" not in runs[0]  # 列表不含大字段
        assert "json_data" not in runs[0]

    def test_get_full_record(self, _isolated_db):
        wm = _make_wm_with_data()
        wm.metadata.run_id = "abc123"
        _isolated_db.save_run(wm, report_md="# 测试报告")

        rec = _isolated_db.get_run("abc123")
        assert rec is not None
        assert rec["report_md"] == "# 测试报告"
        assert rec["json_data"]["extracted_data"]["stock_code"] == "600519"

    def test_get_missing_returns_none(self, _isolated_db):
        assert _isolated_db.get_run("nope") is None

    def test_delete(self, _isolated_db):
        wm = _make_wm_with_data()
        wm.metadata.run_id = "abc123"
        _isolated_db.save_run(wm)

        assert _isolated_db.delete_run("abc123") is True
        assert _isolated_db.get_run("abc123") is None
        assert _isolated_db.delete_run("abc123") is False  # 已删除

    def test_multiple_runs_ordered_newest_first(self, _isolated_db):
        for i in range(3):
            wm = _make_wm_with_data()
            wm.metadata.run_id = f"run-{i}"
            _isolated_db.save_run(wm)

        runs = _isolated_db.list_runs(limit=2)
        assert [r["run_id"] for r in runs] == ["run-2", "run-1"]

    def test_save_never_raises_on_bad_data(self, _isolated_db):
        """异常数据不应让保存抛异常（历史持久化不能拖垮管线）。"""
        class BadWM:
            class Meta:
                run_id = "x"
            metadata = Meta()
            extracted_data = None  # 会触发异常

        # 不抛异常即可
        _isolated_db.save_run(BadWM(), report_md="")  # type: ignore
