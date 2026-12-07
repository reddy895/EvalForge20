"""Prompt-response relevance evaluator assessing topical alignment, completeness, and directness."""

from __future__ import annotations

import re
import string
from typing import Any

from src.evalforge.evaluators.base import BaseEvaluator, MetricResult

_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "could", "describe",
    "did", "do", "does", "explain", "for", "from", "give", "how", "i", "in",
    "into", "is", "it", "its", "list", "me", "of", "on", "or", "please",
    "tell", "that", "the", "their", "them", "there", "these", "this", "to",
    "was", "what", "when", "where", "which", "who", "why", "will", "with", "you",
}

_EVASIVE_PREFIXES = (
    "i cannot answer",
    "i am unable to",
    "as an ai",
    "sorry, i don't know",
    "i don't have information",
)


def _content_tokens(text: str) -> set[str]:
    clean = text.lower().translate(str.maketrans("", "", string.punctuation))
    return {tok for tok in re.findall(r"\w+", clean) if len(tok) > 1 and tok not in _STOP_WORDS}


class RelevanceEvaluator(BaseEvaluator):
    """Evaluates whether the model response directly addresses the prompt or reference intent."""

    evaluator_id: str = "relevance"
    name: str = "relevance"
    version: str = "1.0.0"
    strategy: str = "heuristic"
    is_deterministic: bool = True
    requires_reference: bool = False
    required_inputs: list[str] = ["prediction"]

    def __init__(self, threshold: float = 0.5, **kwargs: Any) -> None:
        super().__init__(
            name="relevance",
            evaluator_id="relevance",
            strategy="heuristic",
            requires_reference=False,
            description="Assesses topical relevance to prompt intent, key-term coverage, and non-evasiveness.",
            **kwargs,
        )
        self.threshold = threshold

    async def evaluate(
        self,
        prediction: str,
        reference: str | None = None,
        context: str | None = None,
        threshold: float | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        eff_threshold = float(threshold if threshold is not None else self.threshold)
        pred_clean = str(prediction or "").strip()
        target_text = str(kwargs.get("prompt") or reference or context or "").strip()

        if not pred_clean:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="prompt_response_relevance",
                details={
                    "empty_output": True,
                    "threshold": eff_threshold,
                    "reason": "Response is empty.",
                },
            )

        if not target_text:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="prompt_response_relevance",
                details={
                    "missing_prompt_and_reference": True,
                    "unavailable": True,
                    "threshold": eff_threshold,
                    "reason": "Neither prompt nor reference was provided to assess relevance.",
                },
            )

        target_tokens = _content_tokens(target_text)
        pred_tokens = _content_tokens(pred_clean)
        overlap = target_tokens & pred_tokens

        # Reference tokens (when distinct from prompt) provide additional topical recall signal
        ref_tokens = _content_tokens(reference) if reference else set()
        ref_overlap = ref_tokens & pred_tokens

        combined_target = target_tokens | ref_tokens
        topic_coverage = (
            len(overlap | ref_overlap) / len(combined_target) if combined_target else 1.0
        )

        # Short factual answers get proportional credit when exact target term appears
        if ref_tokens and ref_tokens.issubset(pred_tokens):
            topic_coverage = max(topic_coverage, 0.85)

        lower_pred = pred_clean.lower()
        is_evasive = any(lower_pred.startswith(prefix) for prefix in _EVASIVE_PREFIXES)
        directness_bonus = 0.25 if len(pred_clean.split()) >= 1 and not is_evasive else 0.0

        score = round(min(1.0, (0.75 * topic_coverage) + directness_bonus), 4)
        if is_evasive and topic_coverage < 0.3:
            score = round(min(score, 0.25), 4)

        passed = score >= eff_threshold
        return MetricResult(
            name=self.name,
            score=score,
            passed=passed,
            method="prompt_response_relevance",
            details={
                "topic_coverage": round(topic_coverage, 4),
                "matched_terms": sorted(overlap | ref_overlap),
                "target_terms_count": len(combined_target),
                "is_evasive": is_evasive,
                "threshold": eff_threshold,
            },
        )
