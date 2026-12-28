from evals.retrieval import metrics


def test_dual_source_and_missing():
    scores = metrics(["x", "a", "a", "b"], ["a", "b"])
    assert scores == {"recall@1": 0, "recall@3": .5, "recall@5": 1,
                      "mrr@5": .5, "citation_hit@1": 0, "all_sources@3": 0}
    assert not any(metrics([], ["x"]).values())


def test_wrapped_table_label():
    from src.storage.retrieval import table_features
    labels, comparative = table_features("2024年 2023年 2022年\n归属于上市公司股东的净\n1,200 800 700\n利润")
    assert "归母净利润" in labels and comparative


def test_archived_benchmark_recomputes():
    import hashlib
    import json
    from statistics import mean

    from evals.retrieval import ROOT
    from src.storage.retrieval import MODES

    data = json.loads((ROOT.parent / "docs/architecture/phase-3.3/retrieval.json").read_text())
    raw = (ROOT / "questions.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == data["questions_sha256"]
    gold = {q["id"]: q["sources"] for q in json.loads(raw) if q["type"] <= 6}
    assert sum(f["pages"] for f in data["files"]) == 157
    for mode in MODES:
        rows = [r for r in data["rows"] if r["mode"] == mode]
        assert len(rows) == len(gold) == 50 and {r["id"] for r in rows} == set(gold)
        for row in rows:
            assert metrics(row["hits"], gold[row["id"]]) == row["scores"]
        for key in rows[0]["scores"]:
            assert round(mean(r["scores"][key] for r in rows), 4) == data["summary"][mode][key]
