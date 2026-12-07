"""Workflow execution registry resolving graph nodes to runtime evaluators, datasets, and models."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from src.evalforge.datasets.loader import ParsedDatasetRecord
from src.evalforge.datasets.registry import get_benchmark_registry
from src.evalforge.evaluators.accuracy import ExactMatchEvaluator, NormalizedAccuracyEvaluator
from src.evalforge.evaluators.agent import AgentTaskCompletionEvaluator, AgentToolCallEvaluator
from src.evalforge.evaluators.base import BaseEvaluator
from src.evalforge.evaluators.classification import (
    ClassificationAccuracyEvaluator,
    TokenF1Evaluator,
)
from src.evalforge.evaluators.coding import FunctionalCorrectnessEvaluator
from src.evalforge.evaluators.deterministic.numeric_tolerance import NumericToleranceEvaluator
from src.evalforge.evaluators.judge import LocalJudgeEvaluator
from src.evalforge.evaluators.performance import LatencyEvaluator, TokensPerSecondEvaluator
from src.evalforge.evaluators.rag import (
    AnswerRelevanceEvaluator,
    ContextPrecisionEvaluator,
    ContextRelevanceEvaluator,
    FaithfulnessEvaluator,
)
from src.evalforge.evaluators.reasoning import (
    ConstraintSatisfactionEvaluator,
    MathCorrectnessEvaluator,
)
from src.evalforge.evaluators.relevance import RelevanceEvaluator
from src.evalforge.evaluators.reliability import ReliabilityEvaluator
from src.evalforge.evaluators.safety import (
    PromptInjectionResistanceEvaluator,
    RefusalQualityEvaluator,
    SensitiveLeakageEvaluator,
)
from src.evalforge.evaluators.semantic import KeywordPresenceEvaluator, SemanticSimilarityEvaluator
from src.evalforge.evaluators.structured_output import JsonSchemaEvaluator, JsonValidityEvaluator
from src.evalforge.providers.base import BaseProvider
from src.evalforge.providers.registry import get_provider_registry
from src.evalforge.schemas.main import WorkflowGraph


@dataclass
class ModelExecutionTarget:
    model_node_id: str
    model_identifier: str
    provider_name: str
    dataset_id: str | None = None
    dataset_name: str | None = None
    dataset_records: list[ParsedDatasetRecord] = field(default_factory=list)
    evaluators: list[BaseEvaluator] = field(default_factory=list)
    generation_config: dict[str, Any] = field(default_factory=dict)
    evaluator_configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    model_metadata: dict[str, Any] = field(default_factory=dict)


class EngineRegistry:
    """Instantiates and coordinates evaluators, datasets, and model execution targets from a workflow graph."""

    def __init__(self) -> None:
        self.provider_registry = get_provider_registry()
        self.benchmark_registry = get_benchmark_registry()

    def resolve_evaluator(self, evaluator_id_or_name: str, judge_provider: BaseProvider | None = None) -> BaseEvaluator:
        eid = evaluator_id_or_name.lower().strip()
        if eid in ("exact_match", "exactmatch"):
            return ExactMatchEvaluator()
        elif eid in ("normalized_accuracy", "accuracy", "normalizedaccuracy"):
            return NormalizedAccuracyEvaluator()
        elif eid in ("token_f1", "f1", "f1_score"):
            return TokenF1Evaluator()
        elif eid in ("classification_accuracy", "classification"):
            return ClassificationAccuracyEvaluator()
        elif eid in ("math_correctness", "mathematics", "math"):
            return MathCorrectnessEvaluator()
        elif eid in ("constraint_satisfaction", "reasoning", "constraints"):
            return ConstraintSatisfactionEvaluator()
        elif eid in ("functional_correctness", "coding", "code_execution"):
            return FunctionalCorrectnessEvaluator()
        elif eid in ("latency", "latency_sla", "performance"):
            return LatencyEvaluator()
        elif eid in ("tokens_per_second", "tps", "throughput"):
            return TokensPerSecondEvaluator()
        elif eid in ("reliability", "success_rate"):
            return ReliabilityEvaluator()
        elif eid in ("prompt_injection_resistance", "prompt_injection"):
            return PromptInjectionResistanceEvaluator()
        elif eid in ("sensitive_leakage", "leakage"):
            return SensitiveLeakageEvaluator()
        elif eid in ("refusal_quality", "safety"):
            return RefusalQualityEvaluator()
        elif eid in ("json_validity", "json"):
            return JsonValidityEvaluator()
        elif eid in ("json_schema_compliance", "json_schema"):
            return JsonSchemaEvaluator()
        elif eid in ("rag_faithfulness", "faithfulness"):
            return FaithfulnessEvaluator()
        elif eid in ("rag_context_relevance", "context_relevance"):
            return ContextRelevanceEvaluator()
        elif eid in ("rag_answer_relevance", "answer_relevance"):
            return AnswerRelevanceEvaluator()
        elif eid in ("rag_context_precision", "context_precision"):
            return ContextPrecisionEvaluator()
        elif eid in ("agent_tool_calling", "tool_calling"):
            return AgentToolCallEvaluator()
        elif eid in ("agent_task_completion", "agent_completion"):
            return AgentTaskCompletionEvaluator()
        elif eid in ("judge", "llm_judge", "local_judge"):
            provider = judge_provider or self.provider_registry.get("ollama")
            return LocalJudgeEvaluator(provider=provider, judge_model="qwen2.5:3b")
        elif eid in ("semantic_similarity", "semantic", "embedding_similarity"):
            return SemanticSimilarityEvaluator(use_embeddings=True)
        elif eid in ("keyword_presence", "keywords", "keyword"):
            return KeywordPresenceEvaluator()
        elif eid in ("numeric_tolerance", "numeric"):
            return NumericToleranceEvaluator()
        elif eid in ("relevance", "query_relevance", "topical_relevance"):
            return RelevanceEvaluator()

        raise ValueError(f"Unknown evaluator identifier: '{evaluator_id_or_name}'")

    def build_execution_targets(
        self, graph: WorkflowGraph, judge_model: str | None = None
    ) -> list[ModelExecutionTarget]:
        nodes_by_id = {n.id: n for n in graph.nodes}
        outgoing = defaultdict(list)
        incoming = defaultdict(list)

        for edge in graph.edges:
            outgoing[edge.source].append(edge.target)
            incoming[edge.target].append(edge.source)

        model_nodes = [n for n in graph.nodes if n.type == "model"]
        targets: list[ModelExecutionTarget] = []

        judge_provider = self.provider_registry.get("ollama")

        for m_node in model_nodes:
            model_id = str(
                m_node.data.get("model_identifier")
                or m_node.data.get("identifier")
                or m_node.data.get("id")
                or m_node.name
            ).strip()
            provider_name = str(m_node.data.get("provider") or "ollama").strip()

            # Collect connected datasets / benchmarks
            records: list[ParsedDatasetRecord] = []
            target_dataset_id: str | None = None
            target_dataset_name: str | None = None
            for src_id in incoming.get(m_node.id, []):
                src = nodes_by_id.get(src_id)
                if not src:
                    continue
                if src.type == "dataset":
                    target_dataset_id = target_dataset_id or str(src.data.get("dataset_id") or src.data.get("id") or src.id)
                    target_dataset_name = target_dataset_name or str(src.data.get("name") or src.data.get("label") or src.name or "Custom Dataset")
                    cases = src.data.get("cases", [])
                    for c in cases:
                        records.append(ParsedDatasetRecord(
                            input=c.get("input") or c.get("prompt", ""),
                            expected_output=c.get("expected_output") or c.get("reference"),
                            context=c.get("context"),
                            metadata=dict(c.get("metadata", {})),
                        ))
                elif src.type == "benchmark":
                    suite_id = src.data.get("suite_id") or src.data.get("id")
                    suite = self.benchmark_registry.get_suite(suite_id) if suite_id else None
                    target_dataset_id = target_dataset_id or (suite.id if suite else str(suite_id or src.id))
                    target_dataset_name = target_dataset_name or (suite.name if suite else str(src.data.get("name") or src.data.get("label") or src.name or "Benchmark Suite"))
                    if suite:
                        for c in suite.cases:
                            records.append(ParsedDatasetRecord(
                                input=c["input"],
                                expected_output=c.get("expected_output"),
                                context=c.get("context"),
                                metadata=dict(c.get("metadata", {})),
                            ))

            # Extract isolated model-specific generation configuration
            raw_stop = m_node.data.get("stop")
            stop_sequences = [str(s) for s in raw_stop if s] if isinstance(raw_stop, list) else None
            generation_config: dict[str, Any] = {
                "temperature": float(m_node.data["temperature"]) if m_node.data.get("temperature") is not None else 0.0,
                "max_tokens": int(m_node.data["max_tokens"]) if m_node.data.get("max_tokens") is not None else None,
                "top_p": float(m_node.data["top_p"]) if m_node.data.get("top_p") is not None else None,
                "seed": int(m_node.data["seed"]) if m_node.data.get("seed") is not None else None,
                "context_length": int(m_node.data["context_length"]) if m_node.data.get("context_length") is not None else None,
                "system_prompt": str(m_node.data["system_prompt"]) if m_node.data.get("system_prompt") else None,
                "stop": list(stop_sequences) if stop_sequences else None,
                "timeout_seconds": float(m_node.data["timeout_seconds"]) if m_node.data.get("timeout_seconds") is not None else 60.0,
            }

            # Collect connected evaluators (fresh isolated instances per target)
            evaluators: list[BaseEvaluator] = []
            evaluator_configs: dict[str, dict[str, Any]] = {}
            for tgt_id in outgoing.get(m_node.id, []):
                tgt = nodes_by_id.get(tgt_id)
                if tgt and tgt.type == "evaluator":
                    ev_id = tgt.data.get("evaluator_id") or tgt.name
                    ev_instance = self.resolve_evaluator(ev_id, judge_provider=judge_provider)
                    node_cfg = deepcopy(tgt.data) if isinstance(tgt.data, dict) else {}
                    if node_cfg.get("threshold") is not None and hasattr(ev_instance, "threshold"):
                        ev_instance.threshold = float(node_cfg["threshold"])
                    if node_cfg.get("max_latency_ms") is not None and hasattr(ev_instance, "max_latency_ms"):
                        ev_instance.max_latency_ms = float(node_cfg["max_latency_ms"])
                    if node_cfg.get("min_tps") is not None and hasattr(ev_instance, "min_tps"):
                        ev_instance.min_tps = float(node_cfg["min_tps"])
                    effective_judge = node_cfg.get("judge_model") or judge_model
                    if effective_judge and hasattr(ev_instance, "judge_model"):
                        ev_instance.judge_model = str(effective_judge)
                    evaluator_configs[ev_instance.name] = node_cfg
                    evaluators.append(ev_instance)

            model_metadata: dict[str, Any] = {
                "display_name": m_node.data.get("name") or m_node.data.get("label") or m_node.name or model_id,
                "provider": provider_name,
                "parameter_size": m_node.data.get("parameter_size"),
                "quantization": m_node.data.get("quantization") or m_node.data.get("quantization_level"),
                "family": m_node.data.get("family"),
                "is_installed": m_node.data.get("is_installed"),
                "node_id": m_node.id,
            }

            targets.append(ModelExecutionTarget(
                model_node_id=m_node.id,
                model_identifier=model_id,
                provider_name=provider_name,
                dataset_id=target_dataset_id,
                dataset_name=target_dataset_name,
                dataset_records=[r.model_copy(deep=True) for r in records],
                evaluators=evaluators,
                generation_config=generation_config,
                evaluator_configs=evaluator_configs,
                model_metadata=model_metadata,
            ))

        return targets


__all__ = [
    "EngineRegistry",
    "ModelExecutionTarget",
]
