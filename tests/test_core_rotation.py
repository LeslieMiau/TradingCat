from tradingcat.strategies.research_candidates import core_rotation_weights


def test_core_rotation_adds_only_first_ranked_non_core_etf():
    ranked = ["QQQ", "SPY", "TLT", "GLD"]
    assert core_rotation_weights(ranked) == {"SPY": 0.20, "QQQ": 0.15, "TLT": 0.10}
    assert ranked == ["QQQ", "SPY", "TLT", "GLD"]


def test_core_rotation_leaves_unfilled_weight_in_cash():
    assert core_rotation_weights([]) == {"SPY": 0.20, "QQQ": 0.15}
    assert core_rotation_weights(["SPY", "QQQ"]) == {"SPY": 0.20, "QQQ": 0.15}


def test_core_rotation_filters_ineligible_core_and_ranked_etfs():
    ranked = ["SPY", "GLD", "IEF", "VTI"]
    assert core_rotation_weights(ranked, eligible={"QQQ", "IEF", "VTI"}) == {"QQQ": 0.15, "IEF": 0.10}
    assert core_rotation_weights(ranked, eligible=set()) == {}
