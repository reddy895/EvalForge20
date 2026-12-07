"""Exact Match and Case-Normalized Exact Match deterministic metrics."""

import re
import string
from typing import Any

from src.evalforge.evaluators.base import BaseEvaluator, MetricResult


class ExactMatchEvaluator(BaseEvaluator):
    """Strict character-level equality check between prediction and reference answer."""

    name = "exact_match"
    version = "1.1.0"
    strategy = "deterministic"
    is_deterministic = True

    async def evaluate(
        self,
        prediction: str | None,
        reference: str | None = None,
        context: str | None = None,
        case_sensitive: bool = True,
        strip_whitespace: bool = True,
        **kwargs: Any,
    ) -> MetricResult:
        if reference is None:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="strict_string_equality",
                details={"reason": "No reference output provided for exact match.", "missing_reference": True},
            )

        if prediction is None or not isinstance(prediction, str):
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="strict_string_equality",
                details={"reason": "Invalid non-string model response.", "invalid_response": True},
            )

        pred_clean = prediction.strip() if strip_whitespace else prediction
        ref_clean = reference.strip() if strip_whitespace else reference
        if not case_sensitive:
            pred_clean = pred_clean.lower()
            ref_clean = ref_clean.lower()
        is_match = pred_clean == ref_clean

        return MetricResult(
            name=self.name,
            score=1.0 if is_match else 0.0,
            passed=is_match,
            method="strict_string_equality" if case_sensitive else "case_insensitive_exact_match",
            details={
                "prediction_length": len(pred_clean),
                "reference_length": len(ref_clean),
                "empty_output": not bool(prediction.strip()),
                "case_sensitive": case_sensitive,
                "strip_whitespace": strip_whitespace,
                "matched": is_match,
            },
        )


class NormalizedExactMatchEvaluator(BaseEvaluator):
    """Robust normalized exact match removing punctuation, casing differences, and filler articles."""

    name = "normalized_exact_match"
    version = "1.0.0"
    is_deterministic = True

    @staticmethod
    def normalize_text(s: str) -> str:
        """Lowercase, remove punctuation, strip articles, and collapse repeated whitespaces."""
        s = s.lower()
        # Remove punctuation
        s = "".join(ch for ch in s if ch not in set(string.punctuation))
        # Remove articles
        s = re.sub(r"\b(a|an|the)\b", " ", s)
        # Collapse whitespace
        s = " ".join(s.split())
        return s.strip()

    async def evaluate(
        self,
        prediction: str,
        reference: str | None = None,
        context: str | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        if reference is None:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="normalized_text_equality",
                details={"reason": "No reference output provided for normalized match."},
            )

        norm_pred = self.normalize_text(prediction)
        norm_ref = self.normalize_text(reference)
        is_match = norm_pred == norm_ref

        return MetricResult(
            name=self.name,
            score=1.0 if is_match else 0.0,
            passed=is_match,
            method="normalized_text_equality",
            details={
                "normalized_prediction": norm_pred,
                "normalized_reference": norm_ref,
                "matched": is_match,
            },
        )
