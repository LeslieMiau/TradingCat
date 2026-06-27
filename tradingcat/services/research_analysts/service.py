from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from tradingcat.adapters.llm import LLMMessage, LLMProvider


class AnalystOutput(BaseModel):
    analyst_id: str
    summary: str
    bullets: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    risks: list[str] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, object] = Field(default_factory=dict)


class SourceBoundClaim(BaseModel):
    candidate_id: str
    claim_type: Literal["summary", "risk", "tag"]
    text: str
    source_refs: list[str] = Field(default_factory=list)
    confidence: float = 0.5


class SourceBoundValidationError(ValueError):
    pass


class ResearchAnalystService:
    """Advisory-only LLM analyst wrapper.

    The service returns research artifacts only. It never creates Signals,
    OrderIntents, approvals, or broker actions.
    """

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def analyze(self, analyst_id: str, payload: dict[str, Any], *, source_refs: list[str] | None = None) -> AnalystOutput:
        messages = [
            LLMMessage(
                role="system",
                content=(
                    "You are a research analyst. Produce advisory research only. "
                    "Do not recommend trades, orders, approvals, or execution actions."
                ),
            ),
            LLMMessage(role="user", content=_payload_prompt(analyst_id, payload)),
        ]
        response = self._provider.chat(messages, purpose=f"analyst:{analyst_id}")
        bullets = _extract_bullets(response.text)
        return AnalystOutput(
            analyst_id=analyst_id,
            summary=_summary(response.text),
            bullets=bullets,
            confidence=_confidence(payload),
            risks=_extract_risks(response.text),
            source_refs=source_refs or [],
            metadata={
                "provider": response.provider,
                "model": response.model,
                "tokens_in": response.tokens_in,
                "tokens_out": response.tokens_out,
                "cost": response.cost,
                "advisory_only": True,
            },
        )

    def analyze_source_bound(
        self,
        analyst_id: str,
        payload: dict[str, Any],
        *,
        source_refs: list[str],
    ) -> AnalystOutput:
        messages = [
            LLMMessage(
                role="system",
                content=(
                    "You are a source-bound research analyst. Return JSONL only. "
                    "Each line must contain candidate_id, claim_type(summary|risk|tag), text, "
                    "source_refs, confidence. Do not include rankings, trades, orders, approvals, or execution actions."
                ),
            ),
            LLMMessage(role="user", content=_source_bound_payload_prompt(analyst_id, payload, source_refs)),
        ]
        response = self._provider.chat(messages, purpose=f"analyst:{analyst_id}:source_bound")
        claims = _parse_source_bound_claims(response.text, allowed_source_refs=source_refs)
        summary_claims = [claim for claim in claims if claim.claim_type == "summary"]
        risk_claims = [claim for claim in claims if claim.claim_type == "risk"]
        bullets = [claim.text for claim in claims][:8]
        return AnalystOutput(
            analyst_id=analyst_id,
            summary=summary_claims[0].text if summary_claims else bullets[0],
            bullets=bullets,
            confidence=round(sum(claim.confidence for claim in claims) / len(claims), 4),
            risks=[claim.text for claim in risk_claims][:5],
            source_refs=source_refs,
            metadata={
                "provider": response.provider,
                "model": response.model,
                "tokens_in": response.tokens_in,
                "tokens_out": response.tokens_out,
                "cost": response.cost,
                "advisory_only": True,
                "source_bound": True,
                "claim_count": len(claims),
                "unsupported_claims": 0,
            },
        )


def _payload_prompt(analyst_id: str, payload: dict[str, Any]) -> str:
    return f"Analyst: {analyst_id}\nInput payload:\n{payload!r}\nReturn concise summary, bullets, risks."


def _source_bound_payload_prompt(analyst_id: str, payload: dict[str, Any], source_refs: list[str]) -> str:
    return (
        f"Analyst: {analyst_id}\n"
        f"Allowed source_refs: {source_refs!r}\n"
        f"Input payload:\n{payload!r}\n"
        "Return JSONL claims only. Each claim must bind to at least one allowed source_ref."
    )


def _parse_source_bound_claims(text: str, *, allowed_source_refs: list[str]) -> list[SourceBoundClaim]:
    allowed = set(allowed_source_refs)
    claims: list[SourceBoundClaim] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            claim = SourceBoundClaim.model_validate(raw)
        except Exception as exc:  # noqa: BLE001 - normalize parser/validation detail for callers
            raise SourceBoundValidationError(f"invalid source-bound JSONL claim at line {line_number}: {exc}") from exc
        if not claim.source_refs:
            raise SourceBoundValidationError(f"claim at line {line_number} has no source_refs")
        unknown_refs = sorted(set(claim.source_refs) - allowed)
        if unknown_refs:
            raise SourceBoundValidationError(
                f"claim at line {line_number} uses unsupported source_refs: {', '.join(unknown_refs)}"
            )
        if _has_trading_contamination(claim.text):
            raise SourceBoundValidationError(f"claim at line {line_number} has trading contamination")
        claims.append(claim)
    if not claims:
        raise SourceBoundValidationError("source-bound response contained no claims")
    return claims


def _has_trading_contamination(text: str) -> bool:
    lowered = text.casefold()
    blocked_terms = (
        " buy ",
        " sell ",
        " order",
        " approve",
        " execute",
        " target price",
        "止盈",
        "止损",
        "买入",
        "卖出",
        "下单",
        "订单",
        "审批",
        "执行交易",
    )
    padded = f" {lowered} "
    return any(term in padded for term in blocked_terms)


def _summary(text: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip(" -\t")
        if cleaned:
            return cleaned[:600]
    return text[:600]


def _extract_bullets(text: str) -> list[str]:
    bullets = []
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned.startswith(("-", "*")):
            value = cleaned.lstrip("-* ").strip()
            if value:
                bullets.append(value)
    return bullets[:8]


def _extract_risks(text: str) -> list[str]:
    risks = []
    for line in text.splitlines():
        lowered = line.casefold()
        if "risk" in lowered or "风险" in lowered:
            risks.append(line.strip(" -*\t"))
    return risks[:5]


def _confidence(payload: dict[str, Any]) -> float:
    source_count = len(payload.get("sources") or []) if isinstance(payload.get("sources"), list) else 0
    confidence = 0.45 + min(source_count, 4) * 0.1
    return round(min(confidence, 0.85), 4)
