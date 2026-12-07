"""Accuracy evaluation metrics: Exact Match, Normalized Exact Match, and Contains."""

import re
import string
from typing import Any

from src.evalforge.evaluators.base import BaseEvaluator, MetricResult


def normalize_text(text: str, strip_articles: bool = False) -> str:
    """Normalize text by lowercasing, removing punctuation, optional articles, and collapsing whitespace."""
    text = text.lower()
    text = text.translate(str.maketrans("", "", string.punctuation))
    if strip_articles:
        text = re.sub(r"\b(a|an|the)\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class ExactMatchEvaluator(BaseEvaluator):
    """Evaluates string equality between prediction and reference under a documented normalization policy."""

    evaluator_id: str = "exact_match"
    name: str = "exact_match"
    version: str = "1.1.0"
    strategy: str = "deterministic"
    is_deterministic: bool = True
    required_inputs: list[str] = ["prediction", "reference"]

    def __init__(
        self,
        case_sensitive: bool = False,
        strip_whitespace: bool = True,
        whitespace_policy: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            name="exact_match",
            evaluator_id="exact_match",
            strategy="deterministic",
            description="String equality comparison with documented whitespace and case-sensitivity policy.",
            **kwargs,
        )
        self.case_sensitive = case_sensitive
        self.strip_whitespace = strip_whitespace
        self.whitespace_policy = whitespace_policy or ("strip" if strip_whitespace else "preserve")

    @staticmethod
    def _apply_whitespace(value: str, policy: str) -> str:
        if policy == "collapse":
            return re.sub(r"\s+", " ", value).strip()
        if policy == "strip":
            return value.strip()
        return value

    async def evaluate(
        self,
        prediction: str | None,
        reference: str | None = None,
        context: str | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        case_sensitive = bool(kwargs.get("case_sensitive", self.case_sensitive))
        ws_policy = str(kwargs.get("whitespace_policy", self.whitespace_policy))
        policy_summary = {
            "case_sensitive": case_sensitive,
            "whitespace_policy": ws_policy,
        }

        if reference is None:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="exact_match",
                details={
                    "error": "Reference target is required for exact match evaluation",
                    "missing_reference": True,
                    "unavailable": True,
                    "normalization_policy": policy_summary,
                },
            )

        if prediction is None or not isinstance(prediction, str):
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="exact_match",
                details={
                    "error": "Invalid non-string model response",
                    "invalid_response": True,
                    "empty_output": True,
                    "normalization_policy": policy_summary,
                },
            )

        pred_str = self._apply_whitespace(prediction, ws_policy)
        ref_str = self._apply_whitespace(str(reference), ws_policy)

        if not case_sensitive:
            pred_str = pred_str.lower()
            ref_str = ref_str.lower()

        match = pred_str == ref_str
        score = 1.0 if match else 0.0

        return MetricResult(
            name=self.name,
            score=score,
            passed=match,
            method="strict_exact_match" if case_sensitive else "case_insensitive_exact_match",
            details={
                "prediction": prediction,
                "reference": reference,
                "normalized_prediction": pred_str,
                "normalized_reference": ref_str,
                "empty_output": not bool(prediction.strip()),
                "case_sensitive": case_sensitive,
                "whitespace_policy": ws_policy,
                "normalization_policy": policy_summary,
            },
        )


class NormalizedAccuracyEvaluator(BaseEvaluator):
    """Normalized exact match accuracy after removing punctuation, articles, and extra spacing."""

    evaluator_id: str = "normalized_accuracy"
    name: str = "normalized_accuracy"
    version: str = "1.1.0"
    strategy: str = "deterministic"
    is_deterministic: bool = True
    required_inputs: list[str] = ["prediction", "reference"]

    def __init__(self, strip_articles: bool = True, **kwargs: Any) -> None:
        super().__init__(
            name="normalized_accuracy",
            evaluator_id="normalized_accuracy",
            strategy="deterministic",
            description="Normalized text equality ignoring punctuation, filler articles, extra whitespace, and casing.",
            **kwargs,
        )
        self.strip_articles = strip_articles

    async def evaluate(
        self,
        prediction: str | None,
        reference: str | None = None,
        context: str | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        policy_summary = {
            "lowercase": True,
            "strip_punctuation": True,
            "strip_articles": self.strip_articles,
            "collapse_whitespace": True,
        }
        if reference is None:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="normalized_accuracy",
                details={
                    "error": "Reference target is required",
                    "missing_reference": True,
                    "unavailable": True,
                    "normalization_policy": policy_summary,
                },
            )

        if prediction is None or not isinstance(prediction, str):
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="normalized_text_match",
                details={
                    "error": "Invalid non-string model response",
                    "invalid_response": True,
                    "empty_output": True,
                    "normalization_policy": policy_summary,
                },
            )

        norm_pred = normalize_text(prediction, strip_articles=self.strip_articles)
        norm_ref = normalize_text(str(reference), strip_articles=self.strip_articles)

        match = norm_pred == norm_ref
        score = 1.0 if match else 0.0

        return MetricResult(
            name=self.name,
            score=score,
            passed=match,
            method="normalized_text_match",
            details={
                "normalized_prediction": norm_pred,
                "normalized_reference": norm_ref,
                "empty_output": not bool(prediction.strip()),
                "normalization_policy": policy_summary,
            },
        )


__all__ = [
    "ExactMatchEvaluator",
    "NormalizedAccuracyEvaluator",
    "normalize_text",
]
