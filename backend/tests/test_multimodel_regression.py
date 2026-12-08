"""End-to-end multi-model regression test validating validation, execution, evaluator differentiation, persistence, and results API."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.evalforge.engine.executor import WorkflowExecutor
from src.evalforge.engine.validator import WorkflowValidator
from src.evalforge.main import app
from src.evalforge.providers.base import BaseProvider
from src.evalforge.providers.cache import get_embedding_cache
from src.evalforge.providers.schemas import (
    InferenceRequest,
    InferenceResponse,
    ModelInfo,
    ProviderCapabilities,
    TokenUsage,
)
from src.evalforge.schemas.main import WorkflowEdge, WorkflowGraph, WorkflowNode


class _DualModelRegressionProvider(BaseProvider):
    """Simulates two distinct local models with different outputs, latencies, and token counts."""

    def __init__(self) -> None:
        super().__init__(name="ollama", display_name="Ollama Regression Double", provider_type="local")
        self.invocations: list[tuple[str, float, str | None]] = []

    async def health_check(self) -> bool:
        return True

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def get_model_capabilities(self, model_id: str) -> ProviderCapabilities:
        return ProviderCapabilities()

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.invocations.append((request.model, request.temperature, request.system_prompt))
        prompt_l = (request.prompt or "").lower()

        if request.model == "llama3.2:latest":
            # Concise exact answers
            text = "Paris" if "france" in prompt_l else "42"
            return InferenceResponse(
                text=text,
                model=request.model,
                provider="ollama",
                latency_ms=25.0,
                usage=TokenUsage(prompt_tokens=12, completion_tokens=2, total_tokens=14),
                raw_metadata={
                    "requested_model": request.model,
                    "resolved_model": request.model,
                    "tokens_per_second": 64.0,
                    "eval_duration_ms": 31.25,
                    "load_duration_ms": 5.0,
                },
            )

        # Verbose factual answers (fails Exact Match, scores well on Relevance & Semantic Similarity)
        text = (
            "The capital city of France is Paris."
            if "france" in prompt_l
            else "The final calculated value equals 42."
        )
        return InferenceResponse(
            text=text,
            model=request.model,
            provider="ollama",
            latency_ms=48.0,
            usage=TokenUsage(prompt_tokens=12, completion_tokens=8, total_tokens=20),
            raw_metadata={
                "requested_model": request.model,
                "resolved_model": request.model,
                "tokens_per_second": 40.0,
                "eval_duration_ms": 200.0,
                "load_duration_ms": 7.0,
            },
        )


@pytest.mark.asyncio
async def test_complete_multimodel_workflow_end_to_end() -> None:
    get_embedding_cache().clear()
    reg_provider = _DualModelRegressionProvider()
    mock_registry = MagicMock()
    mock_registry.get.return_value = reg_provider
    mock_registry.resolve_model_provider.return_value = reg_provider

    graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="ds-regression",
                type="dataset",
                name="RegressionDataset",
                data={
                    "id": "ds-regression",
                    "name": "GeoAndMath",
                    "cases": [
                        {"input": "What is the capital of France?", "expected_output": "Paris"},
                        {"input": "What is 6 multiplied by 7?", "expected_output": "42"},
                    ],
                },
            ),
            WorkflowNode(
                id="m-concise",
                type="model",
                name="llama3.2:latest",
                data={
                    "model_identifier": "llama3.2:latest",
                    "provider": "ollama",
                    "temperature": 0.0,
                    "max_tokens": 32,
                    "system_prompt": "Reply with only the final answer.",
                },
            ),
            WorkflowNode(
                id="m-verbose",
                type="model",
                name="qwen2.5:1.5b",
                data={
                    "model_identifier": "qwen2.5:1.5b",
                    "provider": "ollama",
                    "temperature": 0.2,
                    "max_tokens": 128,
                },
            ),
            WorkflowNode(id="ev-exact", type="evaluator", name="exact_match", data={"evaluator_id": "exact_match"}),
            WorkflowNode(id="ev-rel", type="evaluator", name="relevance", data={"evaluator_id": "relevance"}),
            WorkflowNode(
                id="ev-sem",
                type="evaluator",
                name="semantic_similarity",
                data={"evaluator_id": "semantic_similarity", "threshold": 0.65},
            ),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-regression", target="m-concise"),
            WorkflowEdge(id="e2", source="ds-regression", target="m-verbose"),
            WorkflowEdge(id="e3", source="m-concise", target="ev-exact"),
            WorkflowEdge(id="e4", source="m-concise", target="ev-rel"),
            WorkflowEdge(id="e5", source="m-concise", target="ev-sem"),
            WorkflowEdge(id="e6", source="m-verbose", target="ev-exact"),
            WorkflowEdge(id="e7", source="m-verbose", target="ev-rel"),
            WorkflowEdge(id="e8", source="m-verbose", target="ev-sem"),
        ],
    )

    val_result = WorkflowValidator().validate_graph(graph)
    assert val_result.is_valid is True
    assert val_result.errors == []

    executor = WorkflowExecutor()
    mock_embed = AsyncMock(return_value=[[1.0, 0.0], [0.95, 0.31]])

    with (
        patch.object(executor, "provider_registry", mock_registry),
        patch.object(executor.registry, "provider_registry", mock_registry),
        patch("src.evalforge.evaluators.semantic.OllamaClient.embed", mock_embed),
    ):
        exec_res = await executor.execute_workflow(graph, name="E2E MultiModel Regression")

    assert exec_res["status"] == "COMPLETED"
    assert len(reg_provider.invocations) == 4
    assert ("llama3.2:latest", 0.0, "Reply with only the final answer.") in reg_provider.invocations
    assert ("qwen2.5:1.5b", 0.2, None) in reg_provider.invocations

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Both /api/executions/{id}/results and /api/evaluations/{id}/results must serve complete state
        r1 = await client.get(f"/api/executions/{exec_res['execution_id']}/results")
        r2 = await client.get(f"/api/evaluations/{exec_res['execution_id']}/results")
        assert r1.status_code == 200
        assert r2.status_code == 200
        data = r1.json()
        assert r2.json()["id"] == data["id"]

    summaries = {s["model_id"]: s for s in data["model_summaries"]}
    assert set(summaries.keys()) == {"llama3.2:latest", "qwen2.5:1.5b"}

    concise = summaries["llama3.2:latest"]
    verbose = summaries["qwen2.5:1.5b"]

    assert concise["evaluator_breakdown"]["exact_match"]["mean_score"] == 1.0
    assert concise["evaluator_breakdown"]["exact_match"]["strategy"] == "deterministic"
    assert verbose["evaluator_breakdown"]["exact_match"]["mean_score"] == 0.0
    assert verbose["evaluator_breakdown"]["exact_match"]["metric_status"] == "genuine_zero"
    assert verbose["evaluator_breakdown"]["relevance"]["mean_score"] > 0.5
    assert verbose["evaluator_breakdown"]["semantic_similarity"]["strategy"] == "embedding"

    assert concise["tokens_per_second"] == 64.0
    assert verbose["tokens_per_second"] == 40.0
    assert concise["avg_latency_ms"] == 25.0
    assert verbose["avg_latency_ms"] == 48.0
    assert len(data["case_results"]) == 4
    assert all(c["prompt_tokens"] == 12 for c in data["case_results"])
    assert data["compatibility"]["all_compatible"] is False
