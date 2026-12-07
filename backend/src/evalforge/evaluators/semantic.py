"""Semantic similarity (embedding cosine with transparent lexical fallback) and keyword evaluators."""

import math
import re
import string
from typing import Any

from src.evalforge.evaluators.base import BaseEvaluator, MetricResult
from src.evalforge.providers.cache import get_embedding_cache
from src.evalforge.providers.ollama.client import OllamaClient, get_ollama_client

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text:latest"


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute bounded cosine similarity in [0.0, 1.0] for two embedding vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    raw_cos = dot / (norm_a * norm_b)
    return round(max(0.0, min(1.0, raw_cos)), 4)


class SemanticSimilarityEvaluator(BaseEvaluator):
    """Computes semantic similarity using local Ollama embeddings with transparent lexical fallback."""

    evaluator_id: str = "semantic_similarity"
    name: str = "semantic_similarity"
    version: str = "2.0.0"
    strategy: str = "embedding"
    is_deterministic: bool = True
    requires_reference: bool = True
    required_inputs: list[str] = ["prediction", "reference"]

    def __init__(
        self,
        embedding_model: str | None = None,
        use_embeddings: bool | None = None,
        embedding_client: OllamaClient | None = None,
        threshold: float = 0.65,
        require_embeddings: bool = False,
        **kwargs: Any,
    ) -> None:
        resolved_use_embeddings = bool(
            use_embeddings
            if use_embeddings is not None
            else (embedding_client is not None or embedding_model is not None)
        )
        super().__init__(
            name="semantic_similarity",
            evaluator_id="semantic_similarity",
            strategy="embedding",
            is_deterministic=not resolved_use_embeddings,
            description="Embedding cosine similarity via local Ollama embedding model with lexical fallback.",
            **kwargs,
        )
        self.embedding_model = embedding_model or DEFAULT_EMBEDDING_MODEL
        self.use_embeddings = resolved_use_embeddings
        self.embedding_client = embedding_client
        self.threshold = threshold
        self.require_embeddings = require_embeddings

    @staticmethod
    def get_ngrams(tokens: list[str], n: int) -> set[str]:
        if len(tokens) < n:
            return set(tokens)
        return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}

    @staticmethod
    def clean_tokens(text: str) -> list[str]:
        clean = text.lower()
        clean = "".join(ch for ch in clean if ch not in set(string.punctuation))
        return re.findall(r"\w+", clean)

    async def _compute_embedding_similarity(
        self,
        prediction: str,
        reference: str,
        model_name: str,
        client: OllamaClient | None = None,
    ) -> tuple[float, int]:
        cache = get_embedding_cache()
        vec_pred = cache.get(model_name, prediction)
        vec_ref = cache.get(model_name, reference)

        missing: list[str] = []
        if vec_pred is None:
            missing.append(prediction)
        if vec_ref is None and reference != prediction:
            missing.append(reference)

        if missing:
            effective_client = client or self.embedding_client or get_ollama_client()
            vectors = await effective_client.embed(model_name, missing, timeout=15.0)
            if len(vectors) != len(missing):
                raise RuntimeError(f"Expected {len(missing)} embeddings, got {len(vectors)}.")
            for txt, vec in zip(missing, vectors, strict=True):
                cache.set(model_name, txt, vec)
            vec_pred = cache.get(model_name, prediction)
            vec_ref = cache.get(model_name, reference)

        if vec_pred is None or vec_ref is None:
            raise RuntimeError("Failed to resolve prediction/reference embedding vectors.")

        return _cosine_similarity(vec_pred, vec_ref), len(vec_pred)

    async def evaluate(
        self,
        prediction: str,
        reference: str | None = None,
        context: str | None = None,
        threshold: float | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        effective_threshold = float(threshold if threshold is not None else self.threshold)
        model_name = str(kwargs.get("embedding_model") or self.embedding_model)
        should_embed = bool(kwargs.get("use_embeddings", self.use_embeddings))
        scoring_config = {
            "threshold": effective_threshold,
            "embedding_model": model_name if should_embed else None,
            "use_embeddings": should_embed,
        }

        if reference is None:
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="ollama_embedding_cosine" if should_embed else "ngram_jaccard_similarity",
                details={
                    "reason": "No reference output provided for similarity calculation.",
                    "missing_reference": True,
                    "scoring_config": scoring_config,
                },
            )

        pred_str = str(prediction)
        ref_str = str(reference)

        if not pred_str.strip() and not ref_str.strip():
            return MetricResult(
                name=self.name,
                score=1.0,
                passed=1.0 >= effective_threshold,
                method="ollama_embedding_cosine" if should_embed else "ngram_jaccard_similarity",
                details={"similarity": 1.0, "scoring_config": scoring_config},
            )

        if not pred_str.strip() or not ref_str.strip():
            return MetricResult(
                name=self.name,
                score=0.0,
                passed=False,
                method="ollama_embedding_cosine" if should_embed else "ngram_jaccard_similarity",
                details={"similarity": 0.0, "empty_output": not bool(pred_str.strip()), "scoring_config": scoring_config},
            )

        fallback_reason: str | None = None
        if should_embed:
            try:
                sim, dims = await self._compute_embedding_similarity(pred_str, ref_str, model_name)
                return MetricResult(
                    name=self.name,
                    score=sim,
                    passed=sim >= effective_threshold,
                    method="ollama_embedding_cosine",
                    details={
                        "is_estimate": False,
                        "is_fallback": False,
                        "embedding_model": model_name,
                        "embedding_dimensions": dims,
                        "cosine_similarity": sim,
                        "threshold": effective_threshold,
                        "scoring_config": scoring_config,
                    },
                )
            except Exception as exc:
                if self.require_embeddings:
                    raise
                fallback_reason = str(exc)

        p_tokens = self.clean_tokens(pred_str)
        r_tokens = self.clean_tokens(ref_str)

        if not p_tokens or not r_tokens:
            score = 1.0 if not p_tokens and not r_tokens else 0.0
            return MetricResult(
                name=self.name,
                score=score,
                passed=score >= effective_threshold,
                method="ngram_jaccard_fallback" if fallback_reason else "ngram_jaccard_similarity",
                details={
                    "similarity": score,
                    "is_estimate": True,
                    "is_fallback": bool(fallback_reason),
                    "fallback_reason": fallback_reason,
                    "embedding_model": model_name if fallback_reason else None,
                    "scoring_config": scoring_config,
                },
            )

        # Unigrams & Bigrams sets
        p_uni = set(p_tokens)
        r_uni = set(r_tokens)
        uni_jaccard = len(p_uni & r_uni) / len(p_uni | r_uni)

        p_bi = self.get_ngrams(p_tokens, 2)
        r_bi = self.get_ngrams(r_tokens, 2)
        bi_jaccard = len(p_bi & r_bi) / len(p_bi | r_bi) if (p_bi | r_bi) else uni_jaccard

        # Blended similarity score (60% unigram + 40% bigram)
        combined_sim = round(0.6 * uni_jaccard + 0.4 * bi_jaccard, 4)
        passed = combined_sim >= effective_threshold

        return MetricResult(
            name=self.name,
            score=combined_sim,
            passed=passed,
            method="ngram_jaccard_fallback" if fallback_reason else "ngram_jaccard_similarity",
            details={
                "is_estimate": True,
                "is_fallback": bool(fallback_reason),
                "fallback_reason": fallback_reason,
                "embedding_model": model_name if fallback_reason else None,
                "unigram_jaccard": round(uni_jaccard, 4),
                "bigram_jaccard": round(bi_jaccard, 4),
                "combined_similarity": combined_sim,
                "threshold": effective_threshold,
                "scoring_config": scoring_config,
            },
        )


class KeywordPresenceEvaluator(BaseEvaluator):
    """Verifies that all required keywords or key concepts appear in the model prediction."""

    evaluator_id: str = "keyword_presence"
    name: str = "keyword_presence"
    version: str = "1.0.0"
    is_deterministic: bool = True
    required_inputs: list[str] = ["prediction"]

    def __init__(self, required_keywords: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(
            name="keyword_presence",
            evaluator_id="keyword_presence",
            description="Verifies the presence of key terms and concepts in output text.",
            **kwargs,
        )
        self.required_keywords = required_keywords or []

    async def evaluate(
        self,
        prediction: str,
        reference: str | None = None,
        context: str | None = None,
        keywords: list[str] | None = None,
        **kwargs: Any,
    ) -> MetricResult:
        target_kws = keywords or self.required_keywords
        if not target_kws and reference:
            # Extract key nouns/terms from reference if no explicit list
            target_kws = [k for k in reference.lower().split() if len(k) > 4]

        if not target_kws:
            return MetricResult(
                name=self.name,
                score=1.0,
                passed=True,
                method="keyword_presence",
                details={"message": "No keywords specified for matching"},
            )

        pred_lower = str(prediction).lower()
        found = [kw for kw in target_kws if kw.lower() in pred_lower]
        missing = [kw for kw in target_kws if kw.lower() not in pred_lower]

        score = len(found) / len(target_kws) if target_kws else 1.0
        passed = len(missing) == 0

        return MetricResult(
            name=self.name,
            score=round(score, 4),
            passed=passed,
            method="keyword_containment",
            details={
                "total_keywords": len(target_kws),
                "found_keywords": found,
                "missing_keywords": missing,
            },
        )


__all__ = [
    "SemanticSimilarityEvaluator",
    "KeywordPresenceEvaluator",
]
