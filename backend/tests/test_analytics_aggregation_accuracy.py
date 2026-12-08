"""Tests verifying evaluator breakdowns, metric_status classification, compatibility warnings, and AnalyticsService."""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from src.evalforge.database.models import ExecutionRecord, ExperimentRecord
from src.evalforge.database.session import get_db_context
from src.evalforge.main import app


@pytest.mark.asyncio
async def test_execution_results_evaluator_breakdown_zero_vs_unavailable_and_compatibility() -> None:
    exec_id = f"exec-agg-{uuid.uuid4().hex[:8]}"
    async with get_db_context() as session:
        session.add(ExecutionRecord(id=exec_id, workflow_id=None, status="COMPLETED_WITH_ERRORS", total_steps=4, completed_steps=4))
        session.add(
            ExperimentRecord(
                id=f"exp-a-{uuid.uuid4().hex[:6]}",
                execution_id=exec_id,
                workflow_id=None,
                name="MultiEval - llama3.2:latest",
                model_identifier="llama3.2:latest",
                dataset_id="ds-1",
                evaluator_ids_json=json.dumps(["exact_match", "relevance"]),
                status="COMPLETED",
                metrics_json=json.dumps({
                    "total_cases": 2,
                    "evaluated_cases": 2,
                    "passed_cases": 0,
                    "failed_cases": 2,
                    "error_cases": 0,
                    "pass_rate": 0.0,
                    "exact_match": 0.0,
                    "relevance": 0.85,
                    "avg_latency_ms": 22.4,
                    "tokens_per_second": None,
                }),
                parameters_json=json.dumps({
                    "provider": "ollama",
                    "dataset_name": "Dataset Alpha",
                    "generation_config": {"temperature": 0.0},
                    "execution_metadata": {"dataset_id": "ds-1"},
                    "cases": [
                        {
                            "case_index": 1,
                            "prompt": "Capital of France?",
                            "expected_output": "Paris",
                            "actual_output": "The capital of France is Paris.",
                            "passed": False,
                            "inference_status": "completed",
                            "latency_ms": 20.0,
                            "evaluators": {
                                "exact_match": {"score": 0.0, "passed": False, "strategy": "deterministic"},
                                "relevance": {"score": 0.85, "passed": True, "strategy": "heuristic"},
                            },
                        },
                        {
                            "case_index": 2,
                            "prompt": "Capital of Japan?",
                            "expected_output": "Tokyo",
                            "actual_output": "The capital of Japan is Tokyo.",
                            "passed": False,
                            "inference_status": "completed",
                            "latency_ms": 24.8,
                            "evaluators": {
                                "exact_match": {"score": 0.0, "passed": False, "strategy": "deterministic"},
                                "relevance": {"score": 0.85, "passed": True, "strategy": "heuristic"},
                            },
                        },
                    ],
                }),
            )
        )
        session.add(
            ExperimentRecord(
                id=f"exp-b-{uuid.uuid4().hex[:6]}",
                execution_id=exec_id,
                workflow_id=None,
                name="MultiEval - llama3.2:3b",
                model_identifier="llama3.2:3b",
                dataset_id="ds-1",
                evaluator_ids_json=json.dumps(["exact_match"]),
                status="FAILED",
                metrics_json=json.dumps({
                    "total_cases": 2,
                    "evaluated_cases": 0,
                    "passed_cases": 0,
                    "failed_cases": 0,
                    "error_cases": 2,
                    "pass_rate": None,
                    "avg_latency_ms": None,
                }),
                parameters_json=json.dumps({
                    "provider": "ollama",
                    "dataset_name": "Dataset Alpha",
                    "generation_config": {"temperature": 0.7},
                    "execution_metadata": {"dataset_id": "ds-1"},
                    "cases": [
                        {
                            "case_index": 1,
                            "prompt": "Capital of France?",
                            "expected_output": "Paris",
                            "actual_output": "",
                            "passed": False,
                            "inference_status": "error",
                            "latency_ms": None,
                            "error_message": "Connection refused",
                            "evaluators": {
                                "exact_match": {
                                    "score": None,
                                    "passed": False,
                                    "strategy": "deterministic",
                                    "method": "skipped_due_to_inference_error",
                                    "details": {"unavailable": True},
                                },
                            },
                        },
                    ],
                }),
            )
        )
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/executions/{exec_id}/results")
        assert resp.status_code == 200
        data = resp.json()

    summaries = {s["model_id"]: s for s in data["model_summaries"]}
    s_a = summaries["llama3.2:latest"]
    s_b = summaries["llama3.2:3b"]

    # Model A: genuine 0% exact_match & pass_rate, measured relevance, unavailable throughput
    assert s_a["pass_rate"] == 0.0
    assert s_a["metric_status"]["pass_rate"] == "genuine_zero"
    assert s_a["metric_status"]["tokens_per_second"] == "unavailable"
    assert s_a["evaluator_breakdown"]["exact_match"]["mean_score"] == 0.0
    assert s_a["evaluator_breakdown"]["exact_match"]["metric_status"] == "genuine_zero"
    assert s_a["evaluator_breakdown"]["relevance"]["mean_score"] == 0.85
    assert s_a["evaluator_breakdown"]["relevance"]["strategy"] == "heuristic"

    # Model B: 100% failed inference -> None pass_rate/latency, failed metric_status
    assert s_b["pass_rate"] is None
    assert s_b["avg_latency_ms"] is None
    assert s_b["metric_status"]["pass_rate"] == "failed"
    assert s_b["evaluator_breakdown"]["exact_match"]["skipped_count"] == 1
    assert s_b["evaluator_breakdown"]["exact_match"]["metric_status"] == "failed"

    # Overall pass rate is evaluated strictly across evaluated cases (Model A's 0 / 2 -> 0.0)
    assert data["pass_rate"] == 0.0
    assert data["evaluated_cases"] == 2

    # Compatibility check flags differing evaluators, differing temperature, and non-completed status
    assert data["compatibility"]["all_compatible"] is False
    warnings_joined = " ".join(data["compatibility"]["warnings"])
    assert "evaluator sets" in warnings_joined
    assert "decoding configurations" in warnings_joined
    assert "Non-completed" in warnings_joined
