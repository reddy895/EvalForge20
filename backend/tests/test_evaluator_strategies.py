"""Tests validating independent evaluator scoring strategies, configurations, and metadata."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.evalforge.engine.registry import EngineRegistry
from src.evalforge.evaluators.accuracy import ExactMatchEvaluator, NormalizedAccuracyEvaluator
from src.evalforge.evaluators.deterministic.json_schema import JsonSchemaEvaluator
from src.evalforge.evaluators.rag import FaithfulnessEvaluator
from src.evalforge.evaluators.relevance import RelevanceEvaluator
from src.evalforge.evaluators.semantic import SemanticSimilarityEvaluator
from src.evalforge.providers.cache import get_embedding_cache


@pytest.mark.asyncio
async def test_registry_resolves_distinct_evaluator_strategies() -> None:
    reg = EngineRegistry()
    em = reg.resolve_evaluator("exact_match")
    sem = reg.resolve_evaluator("semantic_similarity")
    rel = reg.resolve_evaluator("relevance")
    faith = reg.resolve_evaluator("rag_faithfulness")

    assert em.get_metadata()["strategy"] == "deterministic"
    assert sem.get_metadata()["strategy"] == "embedding"
    assert getattr(sem, "use_embeddings", False) is True
    assert rel.get_metadata()["strategy"] == "heuristic"
    assert faith.get_metadata()["strategy"] == "grounding"

    with pytest.raises(ValueError, match="Unknown evaluator identifier"):
        reg.resolve_evaluator("nonexistent_metric_xyz")


@pytest.mark.asyncio
async def test_exact_match_and_normalized_accuracy_differ_by_policy() -> None:
    em_strict = ExactMatchEvaluator(case_sensitive=True, whitespace_policy="preserve")
    em_loose = ExactMatchEvaluator(case_sensitive=False, whitespace_policy="collapse")
    norm = NormalizedAccuracyEvaluator()

    pred = "  The   Paris! "
    ref = "paris"

    res_strict = await em_strict.evaluate(pred, reference=ref)
    res_loose = await em_loose.evaluate("  paris  ", reference="PARIS")
    res_norm = await norm.evaluate(pred, reference=ref)

    assert res_strict.passed is False
    assert res_loose.passed is True
    assert res_norm.passed is True
    assert res_norm.details["normalization_policy"]["strip_articles"] is True

    missing_ref = await em_strict.evaluate("Paris", reference=None)
    assert missing_ref.passed is False
    assert missing_ref.details["missing_reference"] is True

    invalid_resp = await em_strict.evaluate(None, reference="Paris")
    assert invalid_resp.passed is False
    assert invalid_resp.details["invalid_response"] is True


@pytest.mark.asyncio
async def test_semantic_similarity_uses_embeddings_and_transparent_fallback() -> None:
    get_embedding_cache().clear()

    mock_client = MagicMock()
    mock_client.embed = AsyncMock(return_value=[[1.0, 0.0, 0.0], [0.8, 0.6, 0.0]])

    emb_eval = SemanticSimilarityEvaluator(
        embedding_model="nomic-embed-text:custom",
        use_embeddings=True,
        embedding_client=mock_client,
        threshold=0.75,
    )
    res = await emb_eval.evaluate("Paris is in France.", reference="France's capital city is Paris.")
    assert res.method == "ollama_embedding_cosine"
    assert res.score == 0.8
    assert res.passed is True
    assert res.details["is_fallback"] is False
    assert res.details["embedding_model"] == "nomic-embed-text:custom"
    assert res.details["embedding_dimensions"] == 3

    # Failing embedding backend falls back transparently without crashing
    failing_client = MagicMock()
    failing_client.embed = AsyncMock(side_effect=RuntimeError("Ollama offline"))
    fallback_eval = SemanticSimilarityEvaluator(
        embedding_model="nomic-embed-text:offline",
        use_embeddings=True,
        embedding_client=failing_client,
        threshold=0.5,
    )
    res_fb = await fallback_eval.evaluate(
        "The capital of France is Paris",
        reference="Paris is the capital of France",
    )
    assert res_fb.method == "ngram_jaccard_fallback"
    assert res_fb.details["is_fallback"] is True
    assert "Ollama offline" in res_fb.details["fallback_reason"]
    assert res_fb.score > 0.5


@pytest.mark.asyncio
async def test_evaluators_produce_distinct_scores_for_same_prediction() -> None:
    """Verbose correct answer fails strict Exact Match yet passes Relevance."""
    pred = "The capital city of France is Paris."
    ref = "Paris"
    prompt = "What is the capital city of France?"

    em = ExactMatchEvaluator()
    rel = RelevanceEvaluator(threshold=0.5)

    res_em = await em.evaluate(pred, reference=ref)
    res_rel = await rel.evaluate(pred, reference=ref, prompt=prompt)

    assert res_em.score == 0.0
    assert res_em.passed is False
    assert res_rel.score > 0.7
    assert res_rel.passed is True
    assert res_rel.method == "prompt_response_relevance"


@pytest.mark.asyncio
async def test_faithfulness_reports_supported_and_unsupported_claims() -> None:
    ev = FaithfulnessEvaluator()
    missing = await ev.evaluate("Paris is nice.", context=None)
    assert missing.passed is False
    assert missing.details["missing_context"] is True

    res = await ev.evaluate(
        "Guido created Python in 1991. Mars has seven purple oceans.",
        context="Python was created by Guido van Rossum in 1991.",
    )
    assert len(res.details["supported_claims"]) == 1
    assert len(res.details["unsupported_claims"]) == 1


@pytest.mark.asyncio
async def test_json_schema_evaluator_checks_nested_objects_arrays_and_enums() -> None:
    ev = JsonSchemaEvaluator()
    schema = {
        "type": "object",
        "required": ["meta", "tags"],
        "properties": {
            "meta": {
                "type": "object",
                "required": ["status"],
                "properties": {"status": {"type": "string", "enum": ["ok", "error"]}},
            },
            "tags": {"type": "array", "items": {"type": "string"}},
        },
    }

    bad = await ev.evaluate('{"meta": {"status": "invalid"}, "tags": ["a", 42]}', schema=schema)
    assert bad.passed is False
    assert bad.score == 0.5
    assert any("enum" in err for err in bad.details["type_errors"])
    assert any("tags[1]" in err for err in bad.details["type_errors"])

    good = await ev.evaluate('{"meta": {"status": "ok"}, "tags": ["a", "b"]}', schema=schema)
    assert good.passed is True
    assert good.score == 1.0
