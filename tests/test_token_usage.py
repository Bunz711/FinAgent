from evals.token_usage import usage_totals


def test_archived_token_usage():
    assert list(usage_totals()) == [
        ("model", 21937, 7191, None, 80),
        ("hybrid", 14146, 7826, None, 80),
        ("reports", 107542, 48423, 86272, 6),
    ]
