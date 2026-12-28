from evals.phase46_score import ARCHIVE, read, score


def test_recompute_live_comparison():
    data = read(ARCHIVE / "runs.json")
    result = score(data)
    assert result["counts"]["verified"] == 34
    assert result["counts"]["missing_evidence"] == 6
    assert result["counts"]["outside_scope"] == 2
    assert result["counts"]["unsupported_declined"] == 18
    assert result["paired"]["count"] == 20
    assert result["missing"] == 0 and result["question_tokens"] == 22910
    assert result == read(ARCHIVE / "scores.json")
    # A changed source reference must not keep the credited answer.
    data["questions"][0]["result"]["evidence"].clear()
    assert score(data)["counts"]["citation_failure"] == 1
