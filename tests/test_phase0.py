from evals.baseline import probe


def test_normal_control(tmp_path):
    row = probe("normal", tmp_path)
    assert row["passed"]
    assert sum(row["calls"].values()) == 6


def test_recovery_control(tmp_path):
    row = probe("retry", tmp_path)
    assert row["passed"]
    assert row["calls"]["growth"] == 2


def test_injected_mismatch(tmp_path):
    row = probe("mismatch", tmp_path)
    assert row["passed"]
    assert row["mismatch"] == 1


def test_quality_gate(tmp_path):
    row = probe("empty", tmp_path)
    assert row["calls"] == {}
    assert row["stored_status"] == "insufficient"


def test_partial_history(tmp_path):
    for case in ("timeout", "bad_json"):
        row = probe(case, tmp_path)
        assert row["passed"] and row["stored_status"] == "partial"
