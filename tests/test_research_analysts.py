from __future__ import annotations

from tradingcat.adapters.llm import FakeLLMProvider
from tradingcat.config import LLMConfig
from tradingcat.domain.models import OrderIntent, Signal
from tradingcat.services.llm_budget import LLMBudgetGate
from tradingcat.services.research_analysts import ResearchAnalystService, SourceBoundValidationError


def test_research_analyst_returns_structured_advisory_output():
    gate = LLMBudgetGate(LLMConfig(enabled=True))
    provider = FakeLLMProvider(
        gate,
        response_text="\n".join(
            [
                "Market tone is constructive but not decisive.",
                "- Breadth improved",
                "- Risk: policy headlines remain noisy",
            ]
        ),
    )
    service = ResearchAnalystService(provider)

    output = service.analyze(
        "news",
        {"sources": ["eastmoney", "cls"], "items": [{"title": "policy support"}]},
        source_refs=["https://example.com/news"],
    )

    assert output.analyst_id == "news"
    assert output.summary == "Market tone is constructive but not decisive."
    assert output.bullets == ["Breadth improved", "Risk: policy headlines remain noisy"]
    assert output.risks == ["Risk: policy headlines remain noisy"]
    assert output.source_refs == ["https://example.com/news"]
    assert output.metadata["advisory_only"] is True
    assert len(gate.ledger.list_usage()) == 1


def test_research_analyst_output_is_not_signal_or_order_intent():
    gate = LLMBudgetGate(LLMConfig(enabled=True))
    service = ResearchAnalystService(FakeLLMProvider(gate, response_text="summary"))

    output = service.analyze("technical", {"sources": []})

    assert not isinstance(output, Signal)
    assert not isinstance(output, OrderIntent)
    assert output.metadata["advisory_only"] is True


def test_source_bound_analysis_accepts_jsonl_claims_with_allowed_refs():
    gate = LLMBudgetGate(LLMConfig(enabled=True))
    provider = FakeLLMProvider(
        gate,
        response_text="\n".join(
            [
                '{"candidate_id":"300308","claim_type":"summary","text":"Revenue growth is the main positive input.","source_refs":["fundamentals:300308"],"confidence":0.72}',
                '{"candidate_id":"300308","claim_type":"risk","text":"Policy headlines remain noisy.","source_refs":["news:cls:1"],"confidence":0.61}',
                '{"candidate_id":"300308","claim_type":"tag","text":"growth","source_refs":["fundamentals:300308"],"confidence":0.66}',
            ]
        ),
    )
    service = ResearchAnalystService(provider)

    output = service.analyze_source_bound(
        "news",
        {"candidates": ["300308"], "sources": ["fundamentals:300308", "news:cls:1"]},
        source_refs=["fundamentals:300308", "news:cls:1"],
    )

    assert output.summary == "Revenue growth is the main positive input."
    assert output.risks == ["Policy headlines remain noisy."]
    assert output.bullets == ["Revenue growth is the main positive input.", "Policy headlines remain noisy.", "growth"]
    assert output.metadata["source_bound"] is True
    assert output.metadata["unsupported_claims"] == 0
    assert output.metadata["claim_count"] == 3
    assert output.metadata["advisory_only"] is True


def test_source_bound_analysis_rejects_missing_or_unknown_source_refs():
    gate = LLMBudgetGate(LLMConfig(enabled=True))
    provider = FakeLLMProvider(
        gate,
        response_text='{\"candidate_id\":\"300308\",\"claim_type\":\"summary\",\"text\":\"Unsourced claim.\",\"source_refs\":[\"unknown:ref\"],\"confidence\":0.5}',
    )
    service = ResearchAnalystService(provider)

    try:
        service.analyze_source_bound("news", {"sources": ["news:cls:1"]}, source_refs=["news:cls:1"])
    except SourceBoundValidationError as exc:
        assert "unsupported source_refs" in str(exc)
    else:
        raise AssertionError("expected source-bound validator to reject unknown refs")


def test_source_bound_analysis_rejects_ranking_or_trading_contamination():
    gate = LLMBudgetGate(LLMConfig(enabled=True))
    provider = FakeLLMProvider(
        gate,
        response_text='{\"candidate_id\":\"300308\",\"claim_type\":\"ranking\",\"text\":\"Buy 300308 first.\",\"source_refs\":[\"news:cls:1\"],\"confidence\":0.5}',
    )
    service = ResearchAnalystService(provider)

    try:
        service.analyze_source_bound("news", {"sources": ["news:cls:1"]}, source_refs=["news:cls:1"])
    except SourceBoundValidationError as exc:
        assert "claim_type" in str(exc) or "trading contamination" in str(exc)
    else:
        raise AssertionError("expected source-bound validator to reject ranking/trading contamination")
