"""Regression tests verifying end-to-end model execution correctness and error separation."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.evalforge.engine.executor import WorkflowExecutor
from src.evalforge.engine.registry import EngineRegistry
from src.evalforge.engine.validator import WorkflowValidator
from src.evalforge.evaluators.base import BaseEvaluator
from src.evalforge.providers.mock import MockProvider
from src.evalforge.providers.ollama.provider import OllamaProvider
from src.evalforge.providers.registry import ProviderRegistry
from src.evalforge.providers.schemas import InferenceResponse, TokenUsage
from src.evalforge.schemas.main import WorkflowEdge, WorkflowGraph, WorkflowNode


def test_provider_registry_routes_mock_models_before_family_heuristics() -> None:
    """Mock models containing 'llama' or 'qwen' must resolve to MockProvider, never Ollama."""
    reg = ProviderRegistry()
    assert isinstance(reg.resolve_model_provider("mock-llama-3.1-8b"), MockProvider)
    assert isinstance(reg.resolve_model_provider("mock-qwen-2.5-7b"), MockProvider)
    assert isinstance(reg.resolve_model_provider("mock:custom-test"), MockProvider)
    assert isinstance(reg.resolve_model_provider("llama3.2:latest"), OllamaProvider)
    assert isinstance(reg.resolve_model_provider("ollama:llama3.2:3b"), OllamaProvider)


def test_validator_counts_benchmark_cases_and_rejects_empty_prompts() -> None:
    bad_graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="ds-1",
                type="dataset",
                name="Empty Case DS",
                data={"cases": [{"input": "   ", "expected_output": "x"}]},
            ),
            WorkflowNode(id="m-1", type="model", name="M1", data={"model_identifier": "mock-llama-3.1-8b"}),
            WorkflowNode(id="ev-1", type="evaluator", name="EM", data={"evaluator_id": "exact_match"}),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-1", target="m-1"),
            WorkflowEdge(id="e2", source="m-1", target="ev-1"),
        ],
    )
    res = WorkflowValidator.validate_graph(bad_graph)
    assert res.is_valid is False
    assert any("empty prompt/input" in e.message for e in res.errors)

    bench_graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="b-1",
                type="benchmark",
                name="GK Mini",
                data={"suite_id": "general-knowledge-mini"},
            ),
            WorkflowNode(id="m-1", type="model", name="M1", data={"model_identifier": "mock-llama-3.1-8b"}),
            WorkflowNode(id="ev-1", type="evaluator", name="EM", data={"evaluator_id": "exact_match"}),
        ],
        edges=[
            WorkflowEdge(id="e1", source="b-1", target="m-1"),
            WorkflowEdge(id="e2", source="m-1", target="ev-1"),
        ],
    )
    bench_res = WorkflowValidator.validate_graph(bench_graph)
    assert bench_res.is_valid is True
    assert bench_res.dataset_records_count == 4


def test_engine_registry_preserves_identifiers_and_isolates_records() -> None:
    graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="ds-1",
                type="dataset",
                name="QA Dataset",
                data={"dataset_id": "qa-v1", "cases": [{"input": "Capital of France?", "expected_output": "Paris"}]},
            ),
            WorkflowNode(
                id="m-1",
                type="model",
                name="Llama 3.2 3B Instruct",
                data={"model_identifier": "llama3.2:3b", "provider": "ollama"},
            ),
            WorkflowNode(
                id="m-2",
                type="model",
                name="Mock Qwen",
                data={"model_identifier": "mock-qwen-2.5-7b", "provider": "mock"},
            ),
            WorkflowNode(id="ev-1", type="evaluator", name="EM", data={"evaluator_id": "exact_match"}),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-1", target="m-1"),
            WorkflowEdge(id="e2", source="ds-1", target="m-2"),
            WorkflowEdge(id="e3", source="m-1", target="ev-1"),
            WorkflowEdge(id="e4", source="m-2", target="ev-1"),
        ],
    )
    reg = EngineRegistry()
    targets = reg.build_execution_targets(graph)
    assert len(targets) == 2
    assert targets[0].model_identifier == "llama3.2:3b"
    assert targets[0].dataset_id == "qa-v1"
    assert targets[0].dataset_name == "QA Dataset"
    assert targets[1].model_identifier == "mock-qwen-2.5-7b"
    assert targets[1].provider_name == "mock"
    # Mutating target 0's record must not mutate target 1's record
    targets[0].dataset_records[0].metadata["mutated"] = True
    assert "mutated" not in targets[1].dataset_records[0].metadata


@pytest.mark.asyncio
async def test_workflow_executor_executes_distinct_models_and_separates_errors() -> None:
    """Verify two distinct models produce independent results and inference failure is not marked COMPLETED 0%."""
    executor = WorkflowExecutor()
    provider_a = MagicMock()
    provider_a.name = "ollama"
    provider_a.generate = AsyncMock(
        return_value=InferenceResponse(
            text="Paris",
            model="model-alpha",
            provider="ollama",
            latency_ms=120.0,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            raw_metadata={"resolved_model": "model-alpha", "tokens_per_second": 45.0},
        )
    )

    provider_b = MagicMock()
    provider_b.name = "ollama"
    provider_b.generate = AsyncMock(side_effect=RuntimeError("Model 'model-missing' is not installed in ollama."))

    def fake_resolve(model_id: str, provider_name: str | None = None):
        return provider_a if model_id == "model-alpha" else provider_b

    graph = WorkflowGraph(
        nodes=[
            WorkflowNode(
                id="ds-1",
                type="dataset",
                name="Facts",
                data={"dataset_id": "facts-1", "cases": [{"input": "Capital of France?", "expected_output": "Paris"}]},
            ),
            WorkflowNode(id="m-a", type="model", name="Alpha", data={"model_identifier": "model-alpha"}),
            WorkflowNode(id="m-b", type="model", name="Missing", data={"model_identifier": "model-missing"}),
            WorkflowNode(id="ev-1", type="evaluator", name="EM", data={"evaluator_id": "exact_match"}),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-1", target="m-a"),
            WorkflowEdge(id="e2", source="ds-1", target="m-b"),
            WorkflowEdge(id="e3", source="m-a", target="ev-1"),
            WorkflowEdge(id="e4", source="m-b", target="ev-1"),
        ],
    )

    created_experiments = []

    async def capture_create(**kwargs):
        created_experiments.append(kwargs)
        rec = MagicMock()
        rec.id = f"exp-{len(created_experiments)}"
        rec.status = kwargs["status"]
        rec.parameters = kwargs["parameters"]
        return rec

    with (
        patch.object(executor.provider_registry, "resolve_model_provider", side_effect=fake_resolve),
        patch("src.evalforge.engine.executor.ExperimentRepository.create", side_effect=capture_create),
    ):
        result = await executor.execute_workflow(graph=graph, execution_id="exec-reg-01", name="Multi Test")

    assert result["status"] == "COMPLETED_WITH_ERRORS"
    assert len(created_experiments) == 2

    exp_a, exp_b = created_experiments[0], created_experiments[1]
    assert exp_a["status"] == "COMPLETED"
    assert exp_a["metrics"]["pass_rate"] == 1.0
    assert exp_a["metrics"]["avg_latency_ms"] == 120.0
    assert exp_a["dataset_id"] == "facts-1"
    assert exp_a["parameters"]["cases"][0]["model_id"] == "model-alpha"

    # Missing model failure must be FAILED with pass_rate=None, avg_latency_ms=None, and skipped exact_match
    assert exp_b["status"] == "FAILED"
    assert exp_b["metrics"]["pass_rate"] is None
    assert exp_b["metrics"]["avg_latency_ms"] is None
    assert exp_b["metrics"]["error_cases"] == 1
    case_b = exp_b["parameters"]["cases"][0]
    assert case_b["inference_status"] == "error"
    assert case_b["latency_ms"] is None
    assert case_b["evaluators"]["exact_match"]["score"] is None
    assert case_b["evaluators"]["exact_match"]["method"] == "skipped_due_to_inference_error"


@pytest.mark.asyncio
async def test_workflow_executor_isolates_scoring_exception_from_inference() -> None:
    """If an evaluator raises during scoring, preserve generated output and record evaluator_error."""
    class BrokenEvaluator(BaseEvaluator):
        name = "broken_eval"

        async def evaluate(self, prediction, reference=None, context=None, **kwargs):
            raise ValueError("Scoring boom")

    executor = WorkflowExecutor()
    mock_provider = MagicMock()
    mock_provider.name = "mock"
    mock_provider.generate = AsyncMock(
        return_value=InferenceResponse(text="Paris", model="mock-1", provider="mock", latency_ms=15.0)
    )

    graph = WorkflowGraph(
        nodes=[
            WorkflowNode(id="ds-1", type="dataset", name="DS", data={"cases": [{"input": "Q", "expected_output": "Paris"}]}),
            WorkflowNode(id="m-1", type="model", name="M1", data={"model_identifier": "mock-1", "provider": "mock"}),
            WorkflowNode(id="ev-1", type="evaluator", name="Broken", data={"evaluator_id": "exact_match"}),
        ],
        edges=[
            WorkflowEdge(id="e1", source="ds-1", target="m-1"),
            WorkflowEdge(id="e2", source="m-1", target="ev-1"),
        ],
    )

    captured = []

    async def capture_create(**kwargs):
        captured.append(kwargs)
        rec = MagicMock()
        rec.id = "exp-1"
        rec.status = kwargs["status"]
        rec.parameters = kwargs["parameters"]
        return rec

    with (
        patch.object(executor.provider_registry, "resolve_model_provider", return_value=mock_provider),
        patch.object(executor.registry, "resolve_evaluator", return_value=BrokenEvaluator()),
        patch("src.evalforge.engine.executor.ExperimentRepository.create", side_effect=capture_create),
    ):
        await executor.execute_workflow(graph=graph, execution_id="exec-score-err")

    case = captured[0]["parameters"]["cases"][0]
    assert case["inference_status"] == "completed"
    assert case["actual_output"] == "Paris"
    assert case["latency_ms"] == 15.0
    assert case["evaluators"]["broken_eval"]["method"] == "evaluator_error"
    assert case["evaluators"]["broken_eval"]["score"] is None
