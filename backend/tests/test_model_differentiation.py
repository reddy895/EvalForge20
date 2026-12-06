"""Regression tests verifying independent model inference, parameter isolation, and scoped caching."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.evalforge.engine.executor import WorkflowExecutor
from src.evalforge.main import app
from src.evalforge.providers.base import BaseProvider
from src.evalforge.providers.cache import (
    ScopedEmbeddingCache,
    ScopedInferenceCache,
    build_inference_cache_key,
)
from src.evalforge.providers.schemas import (
    InferenceRequest,
    InferenceResponse,
    ModelInfo,
    ProviderCapabilities,
    TokenUsage,
)
from src.evalforge.schemas.main import WorkflowEdge, WorkflowGraph, WorkflowNode
from src.evalforge.services.model_service import ModelService


class _CapturingProvider(BaseProvider):
    """Test provider recording exact InferenceRequest fields per model identifier."""

    def __init__(self, name: str = "ollama") -> None:
        super().__init__(name=name, display_name="Capturing Provider", provider_type="local")
        self.captured_requests: list[InferenceRequest] = []

    async def health_check(self) -> bool:
        return True

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def get_model_capabilities(self, model_id: str) -> ProviderCapabilities:
        return ProviderCapabilities()

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.captured_requests.append(request.model_copy(deep=True))
        if request.model == "llama3.2:latest":
            text = "Paris"
            tps = 42.5
        elif request.model == "llama3.2:3b":
            text = "The capital of France is Lyon"
            tps = 29.0
        else:
            text = f"response-for-{request.model}"
            tps = 15.0
        return InferenceResponse(
            text=text,
            model=request.model,
            provider=self.name,
            latency_ms=18.5 if request.model == "llama3.2:latest" else 31.0,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            raw_metadata={
                "requested_model": request.model,
                "resolved_model": request.model,
                "tokens_per_second": tps,
            },
        )


def test_scoped_inference_cache_differentiates_models_and_params() -> None:
    cache = ScopedInferenceCache(max_entries=16)
    key_a = build_inference_cache_key(
        provider="ollama",
        model="llama3.2:latest",
        prompt="Capital of France?",
        temperature=0.0,
        max_tokens=64,
    )
    key_b_diff_model = build_inference_cache_key(
        provider="ollama",
        model="qwen2.5:1.5b",
        prompt="Capital of France?",
        temperature=0.0,
        max_tokens=64,
    )
    key_c_diff_temp = build_inference_cache_key(
        provider="ollama",
        model="llama3.2:latest",
        prompt="Capital of France?",
        temperature=0.7,
        max_tokens=64,
    )
    key_d_diff_sys = build_inference_cache_key(
        provider="ollama",
        model="llama3.2:latest",
        prompt="Capital of France?",
        system_prompt="Answer in French.",
        temperature=0.0,
        max_tokens=64,
    )

    assert len({key_a, key_b_diff_model, key_c_diff_temp, key_d_diff_sys}) == 4

    payload = {"text": "Paris", "nested": {"tokens": 3}}
    cache.set(key_a, payload)
    hit = cache.get(key_a)
    assert hit == payload
    hit["nested"]["tokens"] = 999
    assert cache.get(key_a)["nested"]["tokens"] == 3
    assert cache.get(key_b_diff_model) is None


def test_scoped_embedding_cache_isolates_embedding_model() -> None:
    emb_cache = ScopedEmbeddingCache(max_entries=8)
    emb_cache.set("nomic-embed-text:latest", "Paris", [0.1, 0.2, 0.3])
    assert emb_cache.get("nomic-embed-text:latest", "Paris") == [0.1, 0.2, 0.3]
    assert emb_cache.get("mxbai-embed-large:latest", "Paris") is None


@pytest.mark.asyncio
async def test_multi_model_workflow_preserves_independent_configs_and_metadata() -> None:
    capturing_provider = _CapturingProvider(name="ollama")
    mock_registry = MagicMock()
    mock_registry.get.return_value = capturing_provider
    mock_registry.resolve_model_provider.return_value = capturing_provider

    graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="ds-1",
                type="dataset",
                name="GeoMini",
                data={
                    "id": "geo-mini",
                    "name": "GeoMini",
                    "cases": [{"input": "Capital of France?", "expected_output": "Paris"}],
                },
            ),
            WorkflowNode(
                id="m-fast",
                type="model",
                name="llama3.2:latest",
                data={
                    "model_identifier": "llama3.2:latest",
                    "provider": "ollama",
                    "parameter_size": "3.2B",
                    "temperature": 0.0,
                    "max_tokens": 64,
                    "system_prompt": "Answer in one word.",
                    "timeout_seconds": 45,
                },
            ),
            WorkflowNode(
                id="m-alt",
                type="model",
                name="llama3.2:3b",
                data={
                    "model_identifier": "llama3.2:3b",
                    "provider": "ollama",
                    "parameter_size": "3B",
                    "temperature": 0.8,
                    "max_tokens": 128,
                    "seed": 42,
                    "timeout_seconds": 30,
                },
            ),
            WorkflowNode(
                id="ev-1",
                type="evaluator",
                name="exact_match",
                data={"evaluator_id": "exact_match"},
            ),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-1", target="m-fast"),
            WorkflowEdge(id="e2", source="ds-1", target="m-alt"),
            WorkflowEdge(id="e3", source="m-fast", target="ev-1"),
            WorkflowEdge(id="e4", source="m-alt", target="ev-1"),
        ],
    )

    executor = WorkflowExecutor()
    with patch.object(executor, "provider_registry", mock_registry), patch.object(
        executor.registry, "provider_registry", mock_registry
    ):
        res = await executor.execute_workflow(graph, name="Independent Params Test")

    assert res["status"] == "COMPLETED"
    assert len(capturing_provider.captured_requests) == 2

    req_fast, req_alt = capturing_provider.captured_requests
    assert req_fast.model == "llama3.2:latest"
    assert req_fast.temperature == 0.0
    assert req_fast.max_tokens == 64
    assert req_fast.system_prompt == "Answer in one word."
    assert req_fast.timeout == 45.0

    assert req_alt.model == "llama3.2:3b"
    assert req_alt.temperature == 0.8
    assert req_alt.max_tokens == 128
    assert req_alt.seed == 42
    assert req_alt.system_prompt is None
    assert req_alt.timeout == 30.0

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        api_resp = await client.get(f"/api/executions/{res['execution_id']}/results")
        assert api_resp.status_code == 200
        payload = api_resp.json()

    summaries = {s["model_id"]: s for s in payload["model_summaries"]}
    assert set(summaries.keys()) == {"llama3.2:latest", "llama3.2:3b"}
    assert summaries["llama3.2:latest"]["pass_rate"] == 100.0
    assert summaries["llama3.2:3b"]["pass_rate"] == 0.0
    assert summaries["llama3.2:latest"]["generation_config"]["max_tokens"] == 64
    assert summaries["llama3.2:3b"]["generation_config"]["seed"] == 42
    assert summaries["llama3.2:latest"]["execution_metadata"]["resolved_model"] == "llama3.2:latest"
    assert summaries["llama3.2:3b"]["model_metadata"]["parameter_size"] == "3B"


@pytest.mark.asyncio
async def test_model_service_ttl_and_strict_tag_matching() -> None:
    ModelService.invalidate_cache()
    fake_ollama = MagicMock()
    fake_ollama.list_models = AsyncMock(
        return_value=[ModelInfo(id="llama3.2:latest", name="llama3.2:latest", provider="ollama")]
    )
    fake_registry = MagicMock()

    def _get(name: str) -> MagicMock:
        if name == "ollama":
            return fake_ollama
        cloud = MagicMock()
        cloud.is_configured = False
        return cloud

    fake_registry.get.side_effect = _get

    with patch("src.evalforge.services.model_service.get_provider_registry", return_value=fake_registry):
        first = await ModelService.get_all_models()
        await ModelService.get_all_models()
        assert fake_ollama.list_models.await_count == 1

        by_id = {m.id: m for m in first}
        assert by_id["llama3.2:latest"].is_installed is True
        if "llama-3.2-1b" in by_id:
            assert by_id["llama-3.2-1b"].is_installed is False

        ModelService._last_sync_monotonic = (ModelService._last_sync_monotonic or 0.0) - (
            ModelService.CACHE_TTL_SECONDS + 5.0
        )
        await ModelService.get_all_models()
        assert fake_ollama.list_models.await_count == 2

    ModelService.invalidate_cache()
