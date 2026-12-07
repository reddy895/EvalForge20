"""End-to-end visual workflow execution engine with fair benchmarking guarantees."""

import time
import uuid
from datetime import UTC, datetime
from typing import Any

from src.evalforge.core.logging import get_logger
from src.evalforge.database.models import ExecutionRecord
from src.evalforge.database.session import get_db_context
from src.evalforge.datasets.loader import ParsedDatasetRecord
from src.evalforge.engine.events import get_event_broadcaster
from src.evalforge.engine.registry import EngineRegistry
from src.evalforge.engine.scheduler import get_workflow_scheduler
from src.evalforge.engine.validator import WorkflowValidator
from src.evalforge.evaluators.aggregator import compute_percentile
from src.evalforge.experiments.repository import ExperimentRepository
from src.evalforge.hardware.monitor import get_hardware_monitor
from src.evalforge.providers.registry import get_provider_registry
from src.evalforge.providers.schemas import InferenceRequest, InferenceResponse
from src.evalforge.schemas.main import WorkflowGraph

logger = get_logger("evalforge.engine.executor")


class WorkflowExecutor:
    """Executes validated visual node workflows, performing inference and metric calculation."""

    def __init__(self) -> None:
        self.validator = WorkflowValidator()
        self.registry = EngineRegistry()
        self.scheduler = get_workflow_scheduler()
        self.broadcaster = get_event_broadcaster()
        self.hardware_monitor = get_hardware_monitor()
        self.provider_registry = get_provider_registry()

    async def execute_workflow(
        self,
        graph: WorkflowGraph,
        execution_id: str | None = None,
        workflow_id: str | None = None,
        name: str | None = None,
        judge_model_identifier: str | None = None,
    ) -> dict[str, Any]:
        exec_id = execution_id or str(uuid.uuid4())
        workflow_name = name or "Evaluation Workflow"

        # 1. Validate graph structure
        val_result = self.validator.validate_graph(graph)
        if not val_result.is_valid:
            err_msg = "; ".join(e.message for e in val_result.errors)
            await self.broadcaster.broadcast(
                execution_id=exec_id,
                event_type="failed",
                message=f"Validation failed: {err_msg}",
            )
            return {
                "execution_id": exec_id,
                "status": "FAILED",
                "error": err_msg,
                "validation": val_result.model_dump(),
            }

        # 2. Register cancellation token and isolate broadcaster history for this run
        self.broadcaster.reset_execution(exec_id)
        cancel_token = self.scheduler.register_execution(exec_id)
        hw_before = self.hardware_monitor.capture_snapshot()

        targets = self.registry.build_execution_targets(graph, judge_model=judge_model_identifier)
        # Hydrate persisted SQLite dataset records if target referenced dataset_id without inline cases
        for t in targets:
            if not t.dataset_records and t.dataset_id:
                try:
                    from src.evalforge.services.dataset_service import get_dataset_service
                    ds_service = get_dataset_service()
                    ds = await ds_service.get_dataset_by_id(t.dataset_id)
                    if ds and ds.test_cases:
                        t.dataset_name = t.dataset_name or ds.name
                        t.dataset_records = [
                            ParsedDatasetRecord(
                                input=c.prompt or "",
                                expected_output=c.expected_output,
                                context=c.context,
                                metadata=dict(c.metadata_dict or {}),
                            )
                            for c in ds.test_cases
                        ]
                except Exception as exc:
                    logger.warning("Could not hydrate dataset '%s': %s", t.dataset_id, exc)

        total_steps = sum(len(t.dataset_records) for t in targets)
        completed_steps = 0
        logger.info(
            "Pipeline trace [%s]: resolved %d target(s), %d total cases",
            exec_id,
            len(targets),
            total_steps,
        )

        try:
            async with get_db_context() as session:
                rec = await session.get(ExecutionRecord, exec_id)
                if rec:
                    rec.status = "RUNNING"
                    rec.total_steps = total_steps
                    await session.commit()
                else:
                    rec = ExecutionRecord(
                        id=exec_id,
                        workflow_id=workflow_id,
                        status="RUNNING",
                        total_steps=total_steps,
                        completed_steps=0,
                    )
                    session.add(rec)
                    await session.commit()
        except Exception:
            pass

        await self.broadcaster.broadcast(
            execution_id=exec_id,
            event_type="started",
            message=f"Started execution '{workflow_name}' across {len(targets)} models ({total_steps} total cases).",
            total_steps=total_steps,
            completed_steps=0,
            progress_percentage=0.0,
        )

        experiment_records = []

        try:
            # 3. Fair Benchmarking Execution Loop
            for target in targets:
                if cancel_token.is_set():
                    break

                target_started_at = datetime.now(UTC).isoformat()
                model_id = target.model_identifier
                provider = self.provider_registry.resolve_model_provider(
                    model_id,
                    provider_name=target.provider_name,
                )

                case_results: list[dict[str, Any]] = []
                metric_scores: dict[str, list[float]] = {}

                for idx, record in enumerate(target.dataset_records, start=1):
                    if cancel_token.is_set():
                        break

                    case_start = time.perf_counter()
                    inference_started_at = datetime.now(UTC).isoformat()
                    resp: InferenceResponse | None = None
                    exec_err: str | None = None
                    is_timeout = False

                    if not record.input or not record.input.strip():
                        exec_err = "Invalid test case: empty input prompt."
                        prediction = ""
                        latency_ms = 0.0
                    else:
                        gen_cfg = target.generation_config or {}
                        timeout_seconds = float(gen_cfg.get("timeout_seconds") or 60.0)
                        req = InferenceRequest(
                            model=model_id,
                            prompt=record.input,
                            system_prompt=gen_cfg.get("system_prompt"),
                            temperature=float(gen_cfg["temperature"]) if gen_cfg.get("temperature") is not None else 0.0,
                            top_p=float(gen_cfg["top_p"]) if gen_cfg.get("top_p") is not None else None,
                            seed=int(gen_cfg["seed"]) if gen_cfg.get("seed") is not None else None,
                            context_length=int(gen_cfg["context_length"]) if gen_cfg.get("context_length") is not None else None,
                            max_tokens=int(gen_cfg["max_tokens"]) if gen_cfg.get("max_tokens") is not None else None,
                            stop=list(gen_cfg["stop"]) if gen_cfg.get("stop") else None,
                            timeout=timeout_seconds,
                        )
                        try:
                            # Throttled inference execution
                            resp = await self.scheduler.run_throttled(
                                provider.generate(req),
                                timeout=timeout_seconds,
                            )
                            prediction = resp.text if resp else ""
                            latency_ms = resp.latency_ms if resp and resp.latency_ms else (time.perf_counter() - case_start) * 1000.0
                        except TimeoutError:
                            is_timeout = True
                            exec_err = f"Inference timed out after {timeout_seconds:g}s"
                            prediction = ""
                            latency_ms = timeout_seconds * 1000.0
                        except Exception as exc:
                            exec_err = str(exc)
                            prediction = ""
                            latency_ms = (time.perf_counter() - case_start) * 1000.0

                    inference_completed_at = datetime.now(UTC).isoformat()

                    # Separate inference failure from evaluator scoring
                    inference_failed = bool(exec_err or is_timeout)
                    inference_status = (
                        "timeout"
                        if is_timeout
                        else ("error" if exec_err else "completed")
                    )

                    eval_results_serialized: dict[str, dict[str, Any]] = {}
                    scoring_errors: list[str] = []
                    overall_passed = not inference_failed

                    for evaluator in target.evaluators:
                        ev_meta = (
                            evaluator.get_metadata()
                            if hasattr(evaluator, "get_metadata")
                            else {"evaluator_id": evaluator.name, "name": evaluator.name, "strategy": "deterministic", "version": "1.0.0"}
                        )
                        ev_cfg = dict((target.evaluator_configs or {}).get(evaluator.name, {}))
                        clean_ev_cfg = {k: v for k, v in ev_cfg.items() if k not in ("label", "name", "description") and v is not None}

                        if inference_failed and evaluator.name != "reliability":
                            eval_results_serialized[evaluator.name] = {
                                "name": evaluator.name,
                                "evaluator_id": ev_meta.get("evaluator_id", evaluator.name),
                                "strategy": ev_meta.get("strategy", "deterministic"),
                                "version": ev_meta.get("version", "1.0.0"),
                                "config": clean_ev_cfg,
                                "score": None,
                                "passed": False,
                                "method": "skipped_due_to_inference_error",
                                "details": {
                                    "reason": exec_err or "Inference failed",
                                    "is_timeout": is_timeout,
                                    "unavailable": True,
                                },
                            }
                            continue
                        try:
                            eval_kwargs: dict[str, Any] = {
                                "prompt": record.input,
                                "latency_ms": latency_ms,
                                "is_timeout": is_timeout,
                                "error_message": exec_err,
                            }
                            if resp and resp.usage and resp.usage.completion_tokens is not None:
                                eval_kwargs["completion_tokens"] = resp.usage.completion_tokens
                            if isinstance(record.metadata, dict):
                                if record.metadata.get("json_schema"):
                                    eval_kwargs["json_schema"] = record.metadata["json_schema"]
                                if record.metadata.get("required_keywords"):
                                    eval_kwargs["required_keywords"] = record.metadata["required_keywords"]
                            for cfg_key in (
                                "threshold",
                                "case_sensitive",
                                "whitespace_policy",
                                "embedding_model",
                                "schema",
                                "json_schema",
                                "required_fields",
                                "required_keywords",
                                "tolerance",
                            ):
                                if cfg_key in clean_ev_cfg:
                                    eval_kwargs[cfg_key] = clean_ev_cfg[cfg_key]

                            res = await evaluator.evaluate(
                                prediction=prediction,
                                reference=record.expected_output,
                                context=record.context,
                                **eval_kwargs,
                            )
                            serialized_res = res.model_dump()
                            serialized_res.update({
                                "evaluator_id": ev_meta.get("evaluator_id", evaluator.name),
                                "strategy": ev_meta.get("strategy", "deterministic"),
                                "version": ev_meta.get("version", "1.0.0"),
                                "config": clean_ev_cfg,
                            })
                            eval_results_serialized[evaluator.name] = serialized_res
                            is_unavailable = bool(isinstance(res.details, dict) and res.details.get("unavailable"))
                            if not is_unavailable:
                                metric_scores.setdefault(evaluator.name, []).append(res.score)
                            if not res.passed and not is_unavailable:
                                overall_passed = False
                            elif is_unavailable and inference_failed:
                                overall_passed = False
                        except Exception as eval_exc:
                            logger.warning(
                                "Evaluator '%s' failed for case %d on model '%s': %s",
                                evaluator.name,
                                idx,
                                model_id,
                                eval_exc,
                            )
                            scoring_errors.append(f"{evaluator.name}: {eval_exc}")
                            eval_results_serialized[evaluator.name] = {
                                "name": evaluator.name,
                                "evaluator_id": ev_meta.get("evaluator_id", evaluator.name),
                                "strategy": ev_meta.get("strategy", "deterministic"),
                                "version": ev_meta.get("version", "1.0.0"),
                                "config": clean_ev_cfg,
                                "score": None,
                                "passed": False,
                                "method": "evaluator_error",
                                "details": {"error": str(eval_exc), "unavailable": True},
                            }
                            overall_passed = False

                    completed_steps += 1
                    pct = (completed_steps / total_steps) * 100.0 if total_steps > 0 else 100.0

                    resolved_model = (
                        resp.raw_metadata.get("resolved_model")
                        if resp and resp.raw_metadata and resp.raw_metadata.get("resolved_model")
                        else model_id
                    )
                    reported_latency = (
                        round(latency_ms, 2)
                        if not inference_failed and latency_ms is not None and latency_ms > 0
                        else None
                    )
                    raw_meta = (resp.raw_metadata or {}) if (resp and not inference_failed) else {}
                    usage = resp.usage if (resp and not inference_failed) else None
                    prompt_tokens = (
                        usage.prompt_tokens
                        if usage and usage.prompt_tokens is not None
                        else raw_meta.get("prompt_eval_count")
                    )
                    completion_tokens = (
                        usage.completion_tokens
                        if usage and usage.completion_tokens is not None
                        else raw_meta.get("eval_count")
                    )
                    total_tokens: int | None = None
                    if usage and usage.total_tokens is not None:
                        total_tokens = usage.total_tokens
                    elif prompt_tokens is not None or completion_tokens is not None:
                        total_tokens = int(prompt_tokens or 0) + int(completion_tokens or 0)

                    eval_duration_ms = raw_meta.get("eval_duration_ms")
                    load_duration_ms = raw_meta.get("load_duration_ms")
                    case_tps = raw_meta.get("tokens_per_second") if not inference_failed else None
                    if (
                        case_tps is None
                        and not inference_failed
                        and completion_tokens is not None
                        and completion_tokens > 0
                    ):
                        dur_basis_ms = eval_duration_ms if (eval_duration_ms is not None and eval_duration_ms > 0) else reported_latency
                        if dur_basis_ms is not None and dur_basis_ms > 0:
                            case_tps = round(completion_tokens / (dur_basis_ms / 1000.0), 2)

                    case_error = exec_err or ("; ".join(scoring_errors) if scoring_errors else None)
                    case_data = {
                        "case_id": f"{target.dataset_id or 'wf'}-{idx}",
                        "case_index": idx,
                        "model_id": model_id,
                        "model_node_id": target.model_node_id,
                        "provider": provider.name,
                        "resolved_model": resolved_model,
                        "dataset_id": target.dataset_id,
                        "dataset_name": target.dataset_name,
                        "prompt": record.input,
                        "expected_output": record.expected_output,
                        "actual_output": prediction,
                        "passed": overall_passed,
                        "inference_status": inference_status,
                        "inference_started_at": inference_started_at,
                        "inference_completed_at": inference_completed_at,
                        "latency_ms": reported_latency,
                        "error_latency_ms": round(latency_ms, 2) if inference_failed else None,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens,
                        "tokens_per_second": case_tps,
                        "eval_duration_ms": eval_duration_ms,
                        "load_duration_ms": load_duration_ms,
                        "telemetry_available": bool(not inference_failed and (completion_tokens is not None or case_tps is not None)),
                        "evaluators": eval_results_serialized,
                        "error_message": case_error,
                        "scoring_error": "; ".join(scoring_errors) if scoring_errors else None,
                    }
                    case_results.append(case_data)

                    await self.broadcaster.broadcast(
                        execution_id=exec_id,
                        event_type="step_progress",
                        message=(
                            f"[{model_id}] Case {idx}/{len(target.dataset_records)} "
                            + (f"error: {exec_err}" if exec_err else f"evaluated (latency: {latency_ms:.1f}ms).")
                        ),
                        total_steps=total_steps,
                        completed_steps=completed_steps,
                        progress_percentage=pct,
                        data={
                            "model": model_id,
                            "case": case_data,
                        },
                    )

                # Compute aggregate metrics from actual evaluated outcomes
                planned_c = len(target.dataset_records)
                completed_c = len(case_results)
                skipped_c = max(0, planned_c - completed_c)
                timeout_c = sum(1 for c in case_results if c.get("inference_status") == "timeout")
                error_c = sum(1 for c in case_results if c.get("inference_status") != "completed")
                evaluated_c = sum(1 for c in case_results if c.get("inference_status") == "completed")
                passed_c = sum(
                    1
                    for c in case_results
                    if c.get("passed") and c.get("inference_status") == "completed"
                )
                failed_c = max(0, evaluated_c - passed_c)

                error_categories: dict[str, int] = {}
                for c in case_results:
                    err_txt = c.get("error_message")
                    if not err_txt:
                        continue
                    low = str(err_txt).lower()
                    if c.get("inference_status") == "timeout" or "timed out" in low:
                        cat = "timeout"
                    elif "not found" in low or "404" in low or "not installed" in low:
                        cat = "model_unavailable"
                    elif "connect" in low or "connection" in low:
                        cat = "connection_error"
                    elif c.get("scoring_error"):
                        cat = "evaluator_error"
                    elif "empty input prompt" in low:
                        cat = "invalid_dataset_case"
                    else:
                        cat = "inference_error"
                    error_categories[cat] = error_categories.get(cat, 0) + 1

                valid_lats = [
                    c["latency_ms"]
                    for c in case_results
                    if c.get("latency_ms") is not None and c["latency_ms"] > 0 and c.get("inference_status") == "completed"
                ]

                if planned_c == 0 or evaluated_c == 0:
                    target_pass_rate: float | None = None
                    target_status = "FAILED" if (completed_c > 0 and error_c == completed_c) else "COMPLETED"
                elif error_c > 0 or skipped_c > 0:
                    target_pass_rate = round(passed_c / evaluated_c, 4)
                    target_status = "COMPLETED_WITH_ERRORS" if error_c > 0 else "CANCELLED"
                else:
                    target_pass_rate = round(passed_c / evaluated_c, 4)
                    target_status = "COMPLETED"

                if cancel_token.is_set():
                    target_status = "CANCELLED"

                valid_tps = [
                    c["tokens_per_second"]
                    for c in case_results
                    if c.get("tokens_per_second") is not None and c["tokens_per_second"] > 0 and c.get("inference_status") == "completed"
                ]
                prompt_toks = [c["prompt_tokens"] for c in case_results if c.get("prompt_tokens") is not None]
                comp_toks = [c["completion_tokens"] for c in case_results if c.get("completion_tokens") is not None]
                med_lat = round(compute_percentile(valid_lats, 50.0), 2) if valid_lats else None
                p95_lat = round(compute_percentile(valid_lats, 95.0), 2) if valid_lats else None

                aggregated_metrics: dict[str, Any] = {
                    "total_cases": planned_c,
                    "completed_cases": completed_c,
                    "evaluated_cases": evaluated_c,
                    "passed_cases": passed_c,
                    "failed_cases": failed_c,
                    "error_cases": error_c,
                    "timeout_cases": timeout_c,
                    "skipped_cases": skipped_c,
                    "error_categories": error_categories,
                    "execution_success_rate": round(evaluated_c / planned_c, 4) if planned_c > 0 else None,
                    "pass_rate": target_pass_rate,
                    "avg_latency_ms": round(sum(valid_lats) / len(valid_lats), 2) if valid_lats else None,
                    "median_latency_ms": med_lat,
                    "p50_latency_ms": med_lat,
                    "p95_latency_ms": p95_lat,
                    "tokens_per_second": round(sum(valid_tps) / len(valid_tps), 2) if valid_tps else None,
                    "total_prompt_tokens": sum(prompt_toks) if prompt_toks else None,
                    "total_completion_tokens": sum(comp_toks) if comp_toks else None,
                    "total_tokens": (sum(prompt_toks) + sum(comp_toks)) if (prompt_toks or comp_toks) else None,
                }
                for m_name, scores in metric_scores.items():
                    if scores:
                        aggregated_metrics[m_name] = round(sum(scores) / len(scores), 4)

                hw_after = self.hardware_monitor.capture_snapshot()
                first_resolved = next(
                    (c.get("resolved_model") for c in case_results if c.get("resolved_model")),
                    model_id,
                )
                target_completed_at = datetime.now(UTC).isoformat()
                evaluator_defs = [
                    e.get_metadata() if hasattr(e, "get_metadata") else {"name": e.name}
                    for e in target.evaluators
                ]
                execution_metadata = {
                    "execution_id": exec_id,
                    "workflow_id": workflow_id,
                    "model_node_id": target.model_node_id,
                    "requested_model": model_id,
                    "resolved_model": first_resolved,
                    "provider": provider.name,
                    "dataset_id": target.dataset_id,
                    "dataset_name": target.dataset_name,
                    "generation_config": dict(target.generation_config),
                    "evaluator_configs": dict(target.evaluator_configs),
                    "evaluator_definitions": evaluator_defs,
                    "started_at": target_started_at,
                    "completed_at": target_completed_at,
                }

                # Persist Experiment
                exp_record = await ExperimentRepository.create(
                    name=f"{workflow_name} - {model_id}",
                    model_identifier=model_id,
                    workflow_id=workflow_id,
                    execution_id=exec_id,
                    dataset_id=target.dataset_id,
                    evaluator_ids=[e.name for e in target.evaluators],
                    metrics=aggregated_metrics,
                    parameters={
                        "cases": case_results,
                        "dataset_name": target.dataset_name,
                        "provider": provider.name,
                        "resolved_model": first_resolved,
                        "model_metadata": dict(target.model_metadata),
                        "generation_config": dict(target.generation_config),
                        "evaluator_configs": dict(target.evaluator_configs),
                        "execution_metadata": execution_metadata,
                    },
                    hardware={"before": hw_before, "after": hw_after},
                    status=target_status,
                )
                experiment_records.append(exp_record)

            if cancel_token.is_set():
                final_status = "CANCELLED"
                final_error = None
            elif experiment_records and all(e.status == "FAILED" for e in experiment_records):
                final_status = "FAILED"
                first_err = next(
                    (
                        c.get("error_message")
                        for c in (experiment_records[0].parameters.get("cases", []) if hasattr(experiment_records[0], "parameters") else [])
                        if c.get("error_message")
                    ),
                    "All model inference calls failed.",
                )
                final_error = first_err
            elif any(e.status in ("FAILED", "COMPLETED_WITH_ERRORS") for e in experiment_records):
                final_status = "COMPLETED_WITH_ERRORS"
                final_error = None
            else:
                final_status = "COMPLETED"
                final_error = None

            try:
                async with get_db_context() as session:
                    rec = await session.get(ExecutionRecord, exec_id)
                    if rec:
                        rec.status = final_status
                        rec.completed_steps = completed_steps
                        rec.error_message = final_error
                        rec.completed_at = datetime.now(UTC)
                        await session.commit()
            except Exception as exc:
                logger.warning("Failed to update final ExecutionRecord status: %s", exc)

            terminal_event = (
                "cancelled"
                if final_status == "CANCELLED"
                else ("failed" if final_status == "FAILED" else "completed")
            )
            await self.broadcaster.broadcast(
                execution_id=exec_id,
                event_type=terminal_event,
                message=final_error or f"Workflow execution {final_status.lower()}.",
                total_steps=total_steps,
                completed_steps=completed_steps,
                progress_percentage=100.0,
                data={"experiments_count": len(experiment_records), "status": final_status},
            )

            return {
                "execution_id": exec_id,
                "status": final_status,
                "experiments": [e.id for e in experiment_records],
                "total_steps": total_steps,
                "completed_steps": completed_steps,
            }
        finally:
            self.scheduler.unregister_execution(exec_id)


_global_executor: WorkflowExecutor | None = None


def get_workflow_executor() -> WorkflowExecutor:
    global _global_executor
    if _global_executor is None:
        _global_executor = WorkflowExecutor()
    return _global_executor


__all__ = [
    "WorkflowExecutor",
    "get_workflow_executor",
]
