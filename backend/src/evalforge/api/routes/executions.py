"""Modular API routes for workflow execution triggers, SSE streaming, and cancellation."""

import json
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse

from src.evalforge.core.logging import get_logger
from src.evalforge.database.models import ExecutionRecord, ExperimentRecord, WorkflowRecord
from src.evalforge.database.session import get_db_context
from src.evalforge.engine.events import get_event_broadcaster
from src.evalforge.engine.executor import get_workflow_executor
from src.evalforge.engine.scheduler import get_workflow_scheduler
from src.evalforge.schemas.main import ExecutionTriggerRequest, WorkflowGraph
from src.evalforge.storage.models.evaluation import EvaluationRun

logger = get_logger("evalforge.api.routes.executions")

router = APIRouter(prefix="/executions", tags=["executions"])


def _first_not_none(mapping: dict[str, Any], *keys: str) -> Any:
    """Return the first non-None value for any key without treating 0.0 as missing."""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _classify_metric_status(value: Any, *, has_failures: bool = False, all_failed: bool = False) -> str:
    """Distinguish valid zero scores from missing/unavailable or execution-failed metrics."""
    if all_failed and value is None:
        return "failed"
    if value is None:
        return "unavailable"
    try:
        if float(value) == 0.0:
            return "failed" if all_failed and has_failures else "genuine_zero"
    except (TypeError, ValueError):
        return "unavailable"
    return "measured"


@router.post("")
async def trigger_execution(
    payload: ExecutionTriggerRequest, background_tasks: BackgroundTasks
) -> dict[str, Any]:
    executor = get_workflow_executor()
    exec_id = str(uuid.uuid4())
    graph = payload.graph

    if not graph and payload.workflow_id:
        async with get_db_context() as session:
            wf = await session.get(WorkflowRecord, payload.workflow_id)
            if not wf:
                raise HTTPException(status_code=404, detail=f"Workflow '{payload.workflow_id}' not found.")
            graph = WorkflowGraph(**json.loads(wf.graph_json))

    if not graph:
        raise HTTPException(status_code=400, detail="Must provide either 'graph' or valid 'workflow_id'.")

    # Ensure ExecutionRecord is recorded in DB for persistence
    try:
        async with get_db_context() as session:
            rec = ExecutionRecord(
                id=exec_id,
                workflow_id=payload.workflow_id,
                status="RUNNING",
                total_steps=0,
                completed_steps=0,
                logs_json=json.dumps([f"Triggered workflow execution '{payload.execution_name or 'Evaluation Workflow'}'."]),
            )
            session.add(rec)
            await session.commit()
    except Exception as exc:
        logger.warning("Could not persist initial ExecutionRecord: %s", exc)

    # Launch execution as an async background task
    async def _run_job():
        await executor.execute_workflow(
            graph=graph,
            execution_id=exec_id,
            workflow_id=payload.workflow_id,
            name=payload.execution_name,
            judge_model_identifier=payload.judge_model_identifier,
        )

    background_tasks.add_task(_run_job)

    return {
        "execution_id": exec_id,
        "status": "PENDING",
        "message": "Workflow evaluation triggered successfully.",
    }


@router.get("/{execution_id}")
async def get_execution_status(execution_id: str) -> dict[str, Any]:
    broadcaster = get_event_broadcaster()
    events = broadcaster._history.get(execution_id, [])

    status = "PENDING"
    completed = 0
    total = 0
    err = None

    if events:
        last = events[-1]
        completed = last.completed_steps
        total = last.total_steps
        if last.event_type == "completed":
            status = "COMPLETED"
        elif last.event_type == "failed":
            status = "FAILED"
            err = last.message
        elif last.event_type == "cancelled":
            status = "CANCELLED"
        else:
            status = "RUNNING"
    else:
        try:
            async with get_db_context() as session:
                rec = await session.get(ExecutionRecord, execution_id)
                if rec:
                    status = rec.status
                    completed = rec.completed_steps
                    total = rec.total_steps
                    err = rec.error_message
        except Exception:
            pass

    return {
        "id": execution_id,
        "status": status,
        "completed_steps": completed,
        "total_steps": total,
        "error_message": err,
        "events_count": len(events),
    }


@router.get("/{execution_id}/events")
async def stream_execution_events(execution_id: str) -> StreamingResponse:
    broadcaster = get_event_broadcaster()
    return StreamingResponse(
        broadcaster.stream_events(execution_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{execution_id}/results")
async def get_execution_results(execution_id: str) -> dict[str, Any]:
    """Retrieve comprehensive graphical results and individual test cases for an execution run."""
    from sqlalchemy import select

    # 1. Query ExperimentRecords for this execution_id
    async with get_db_context() as session:
        stmt = (
            select(ExperimentRecord)
            .where(ExperimentRecord.execution_id == execution_id)
            .order_by(ExperimentRecord.created_at)
        )
        res = await session.execute(stmt)
        experiments = list(res.scalars().all())

        exec_rec = await session.get(ExecutionRecord, execution_id)

    # 2. If no experiments in DB, check in-memory broadcaster history for live or recent execution
    broadcaster = get_event_broadcaster()
    events = broadcaster._history.get(execution_id, [])

    if not experiments and events:
        # Reconstruct live progress/results from broadcast events
        last_event = events[-1]
        status = "COMPLETED" if last_event.event_type == "completed" else (
            "FAILED" if last_event.event_type == "failed" else (
                "CANCELLED" if last_event.event_type == "cancelled" else "RUNNING"
            )
        )
        models_seen: set[str] = set()
        cases_by_model: dict[str, list[dict[str, Any]]] = {}
        for ev in events:
            if ev.event_type == "step_progress" and ev.data:
                m_id = ev.data.get("model") or "unknown_model"
                models_seen.add(m_id)
                if "case" in ev.data:
                    case_data = dict(ev.data["case"])
                    case_data["model_id"] = m_id
                    cases_by_model.setdefault(m_id, []).append(case_data)

        model_summaries = []
        all_cases = []
        for m_id in sorted(models_seen):
            m_cases = cases_by_model.get(m_id, [])
            all_cases.extend(m_cases)
            tot = len(m_cases)
            passed = sum(1 for c in m_cases if c.get("passed"))
            failed = tot - passed
            latencies = [c.get("latency_ms") for c in m_cases if c.get("latency_ms") is not None]
            avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else None

            model_summaries.append({
                "model_id": m_id,
                "name": m_id,
                "total_cases": tot,
                "completed_cases": tot,
                "passed_cases": passed,
                "failed_cases": failed,
                "pass_rate": round((passed / tot) * 100, 2) if tot > 0 else 0.0,
                "avg_latency_ms": avg_lat,
                "tokens_per_second": None,
                "status": status,
                "metrics": {},
            })

        total_cases_count = sum(s["total_cases"] for s in model_summaries)
        passed_cases_count = sum(s["passed_cases"] for s in model_summaries)
        failed_cases_count = sum(s["failed_cases"] for s in model_summaries)

        valid_lats = [s["avg_latency_ms"] for s in model_summaries if s["avg_latency_ms"] is not None]
        overall_live_lat = round(sum(valid_lats) / len(valid_lats), 2) if valid_lats else None

        return {
            "id": execution_id,
            "execution_id": execution_id,
            "name": "Live Workflow Execution",
            "status": status,
            "dataset_name": "Active Canvas Workflow",
            "models": sorted(models_seen),
            "evaluators": [],
            "total_cases": total_cases_count,
            "completed_cases": total_cases_count,
            "passed_cases": passed_cases_count,
            "failed_cases": failed_cases_count,
            "pass_rate": round((passed_cases_count / total_cases_count) * 100, 2) if total_cases_count > 0 else 0.0,
            "avg_latency_ms": overall_live_lat,
            "total_duration_ms": None,
            "created_at": exec_rec.started_at.isoformat() if exec_rec and exec_rec.started_at else None,
            "completed_at": exec_rec.completed_at.isoformat() if exec_rec and exec_rec.completed_at else None,
            "model_summaries": model_summaries,
            "case_results": all_cases,
            "disagreements": [],
            "distribution": {
                "passed": passed_cases_count,
                "failed": failed_cases_count,
                "skipped": 0,
            },
        }

    # 3. If no experiments for execution_id, check if execution_id is an EvaluationRun ID
    if not experiments:
        async with get_db_context() as session:
            eval_run = await session.get(EvaluationRun, execution_id)
            if eval_run:
                # Load with case results
                from src.evalforge.storage.repositories.evaluation_repo import EvaluationRepository
                repo = EvaluationRepository(session)
                full_run = await repo.get_with_results(execution_id)
                if full_run:
                    c_items = []
                    for c in full_run.results:
                        m_dict = c.metrics or {}
                        u_dict = c.token_usage or {}
                        tps = u_dict.get("tokens_per_second") or m_dict.get("_tokens_per_second")
                        c_items.append({
                            "case_id": c.case_id,
                            "model_id": full_run.model_id,
                            "prompt": c.prompt,
                            "expected_output": c.expected_output,
                            "actual_output": c.actual_output,
                            "passed": c.passed,
                            "latency_ms": c.latency_ms,
                            "tokens_per_second": tps,
                            "assertion_type": m_dict.get("_assertion_type") or "exact_match",
                            "metrics": m_dict,
                            "token_usage": u_dict,
                            "error_message": c.error_message,
                            "created_at": c.created_at.isoformat() if hasattr(c.created_at, "isoformat") else str(c.created_at or ""),
                        })

                    summary_metrics = full_run.summary_metrics or {}
                    metric_avgs = summary_metrics.get("metric_averages") or {}
                    tps_overall = _first_not_none(summary_metrics, "avg_tokens_per_second", "avg_throughput_tok_s")
                    exact_match_score = _first_not_none(metric_avgs, "exact_match")
                    run_all_failed = full_run.status.upper() == "FAILED" or (full_run.completed_cases == 0 and full_run.failed_cases > 0)

                    model_summary = {
                        "model_id": full_run.model_id,
                        "name": full_run.model_id,
                        "total_cases": full_run.total_cases,
                        "completed_cases": full_run.completed_cases,
                        "passed_cases": full_run.passed_cases,
                        "failed_cases": full_run.failed_cases,
                        "pass_rate": round(full_run.pass_rate * 100, 2) if full_run.pass_rate is not None else None,
                        "avg_latency_ms": full_run.avg_latency_ms,
                        "median_latency_ms": _first_not_none(summary_metrics, "p50_latency_ms", "median_latency_ms"),
                        "p95_latency_ms": summary_metrics.get("p95_latency_ms"),
                        "tokens_per_second": tps_overall,
                        "status": full_run.status.upper(),
                        "metric_status": {
                            "pass_rate": _classify_metric_status(full_run.pass_rate, has_failures=full_run.failed_cases > 0, all_failed=run_all_failed),
                            "avg_latency_ms": _classify_metric_status(full_run.avg_latency_ms, has_failures=full_run.failed_cases > 0, all_failed=run_all_failed),
                            "tokens_per_second": _classify_metric_status(tps_overall),
                            "exact_match": _classify_metric_status(exact_match_score),
                        },
                        "metrics": {
                            "exact_match": exact_match_score,
                            "accuracy": full_run.pass_rate,
                        },
                    }

                    dur_ms = None
                    if getattr(full_run, "duration_seconds", None) is not None:
                        dur_ms = round(float(full_run.duration_seconds) * 1000, 2)
                    elif getattr(full_run, "created_at", None) and getattr(full_run, "completed_at", None):
                        dur_ms = round((full_run.completed_at - full_run.created_at).total_seconds() * 1000, 2)

                    return {
                        "id": full_run.id,
                        "execution_id": full_run.id,
                        "name": full_run.name,
                        "status": full_run.status.upper(),
                        "dataset_name": full_run.dataset_name or "Evaluation Benchmark",
                        "models": [full_run.model_id],
                        "evaluators": list(summary_metrics.get("metric_averages", {}).keys()) or ["exact_match"],
                        "total_cases": full_run.total_cases,
                        "completed_cases": full_run.completed_cases,
                        "passed_cases": full_run.passed_cases,
                        "failed_cases": full_run.failed_cases,
                        "pass_rate": round(full_run.pass_rate * 100, 2) if full_run.pass_rate is not None else None,
                        "avg_latency_ms": full_run.avg_latency_ms,
                        "median_latency_ms": summary_metrics.get("p50_latency_ms"),
                        "p95_latency_ms": summary_metrics.get("p95_latency_ms"),
                        "tokens_per_second": tps_overall,
                        "total_duration_ms": dur_ms,
                        "created_at": full_run.created_at.isoformat() if hasattr(full_run.created_at, "isoformat") else str(full_run.created_at or ""),
                        "completed_at": full_run.completed_at.isoformat() if full_run.completed_at and hasattr(full_run.completed_at, "isoformat") else (str(full_run.completed_at) if full_run.completed_at else None),
                        "model_summaries": [model_summary],
                        "case_results": c_items,
                        "disagreements": [],
                        "distribution": {
                            "passed": full_run.passed_cases,
                            "failed": full_run.failed_cases,
                            "skipped": max(0, full_run.total_cases - full_run.completed_cases),
                        },
                    }

        # If not found in EvaluationRun, check if execution_id is directly an ExperimentRecord id
        async with get_db_context() as session:
            single_exp = await session.get(ExperimentRecord, execution_id)
            if single_exp:
                experiments = [single_exp]

    if not experiments:
        # Check if execution record exists even with 0 experiments
        if exec_rec:
            return {
                "id": execution_id,
                "execution_id": execution_id,
                "name": "Evaluation Workflow Run",
                "status": exec_rec.status,
                "dataset_name": "Canvas Workflow",
                "models": [],
                "evaluators": [],
                "total_cases": exec_rec.total_steps,
                "completed_cases": exec_rec.completed_steps,
                "passed_cases": 0,
                "failed_cases": 0,
                "pass_rate": None,
                "avg_latency_ms": None,
                "total_duration_ms": None,
                "created_at": exec_rec.started_at.isoformat() if exec_rec.started_at else None,
                "completed_at": exec_rec.completed_at.isoformat() if exec_rec.completed_at else None,
                "error_message": exec_rec.error_message,
                "model_summaries": [],
                "case_results": [],
                "disagreements": [],
                "distribution": {"passed": 0, "failed": 0, "skipped": 0},
            }
        raise HTTPException(status_code=404, detail=f"Evaluation or Execution run '{execution_id}' not found.")

    # 4. Aggregate data across ExperimentRecords (keeping duplicate model configs isolated)
    model_summaries = []
    all_case_results = []
    all_evaluators: set[str] = set()
    model_names: list[str] = []
    seen_model_counts: dict[str, int] = {}
    workflow_name = experiments[0].name.split(" - ")[0] if " - " in experiments[0].name else experiments[0].name

    for exp in experiments:
        raw_model_id = exp.model_identifier
        seen_model_counts[raw_model_id] = seen_model_counts.get(raw_model_id, 0) + 1
        m_id = (
            raw_model_id
            if seen_model_counts[raw_model_id] == 1
            else f"{raw_model_id} (#{seen_model_counts[raw_model_id]})"
        )
        model_names.append(m_id)
        ev_ids = json.loads(exp.evaluator_ids_json or "[]")
        for ev in ev_ids:
            all_evaluators.add(ev)

        metrics = json.loads(exp.metrics_json or "{}")
        params = json.loads(exp.parameters_json or "{}")
        cases = params.get("cases", [])

        # Enrich cases with isolated copy & model attribution
        for c in cases:
            c_copy = dict(c)
            c_copy["model_id"] = m_id
            c_copy["raw_model_id"] = raw_model_id
            c_copy["experiment_id"] = exp.id
            c_copy["case_id"] = str(c.get("case_index") or len(all_case_results) + 1)
            all_case_results.append(c_copy)

        error_c = metrics.get("error_cases")
        if error_c is None:
            error_c = sum(1 for c in cases if c.get("inference_status") not in (None, "completed"))
        evaluated_c = metrics.get("evaluated_cases")
        if evaluated_c is None:
            evaluated_c = max(0, len(cases) - int(error_c))
        total_c = metrics.get("total_cases") if metrics.get("total_cases") is not None else len(cases)
        skipped_c = metrics.get("skipped_cases")
        if skipped_c is None:
            skipped_c = max(0, int(total_c) - len(cases))
        passed_c = (
            metrics["passed_cases"]
            if metrics.get("passed_cases") is not None
            else sum(1 for c in cases if c.get("passed") and c.get("inference_status", "completed") == "completed")
        )
        failed_c = (
            metrics["failed_cases"]
            if metrics.get("failed_cases") is not None
            else max(0, int(evaluated_c) - int(passed_c))
        )

        pass_rate_val = metrics.get("pass_rate")
        pass_rate_pct = round(pass_rate_val * 100, 2) if pass_rate_val is not None else None

        # Exact match and accuracy metrics extraction without discarding 0.0 scores
        exact_match_score = _first_not_none(metrics, "exact_match")
        accuracy_score = _first_not_none(metrics, "accuracy", "accuracy_score")
        if accuracy_score is None and pass_rate_val is not None:
            accuracy_score = pass_rate_val
        if exact_match_score is None and "exact_match" in ev_ids and evaluated_c > 0:
            exact_match_score = pass_rate_val

        # Measured throughput from verified token metrics or case timings
        tps_val = _first_not_none(metrics, "tokens_per_second", "avg_tokens_per_second", "avg_throughput_tok_s")
        if tps_val is None:
            # Check individual cases for verified positive token measurements
            case_tps = [
                c.get("tokens_per_second")
                for c in cases
                if c.get("tokens_per_second") is not None and c.get("inference_status", "completed") == "completed"
            ]
            if case_tps:
                tps_val = round(sum(case_tps) / len(case_tps), 2)

        model_meta = params.get("model_metadata") if isinstance(params.get("model_metadata"), dict) else {}
        gen_cfg = params.get("generation_config") if isinstance(params.get("generation_config"), dict) else {}
        exec_meta = params.get("execution_metadata") if isinstance(params.get("execution_metadata"), dict) else {}

        # Per-evaluator score breakdown scoped strictly to this model's cases
        evaluator_breakdown: dict[str, dict[str, Any]] = {}
        for ev_name in ev_ids:
            scores_list: list[float] = []
            passed_ev = 0
            eval_count_ev = 0
            skipped_ev = 0
            err_ev = 0
            strategy_ev: str | None = None
            for c in cases:
                ev_map = c.get("evaluators")
                if not isinstance(ev_map, dict) or ev_name not in ev_map:
                    continue
                entry = ev_map[ev_name] or {}
                if strategy_ev is None and entry.get("strategy"):
                    strategy_ev = str(entry["strategy"])
                method_ev = entry.get("method")
                if method_ev == "skipped_due_to_inference_error":
                    skipped_ev += 1
                    continue
                if method_ev == "evaluator_error":
                    err_ev += 1
                    continue
                if isinstance(entry.get("details"), dict) and entry["details"].get("unavailable"):
                    skipped_ev += 1
                    continue
                eval_count_ev += 1
                if entry.get("passed"):
                    passed_ev += 1
                if entry.get("score") is not None:
                    try:
                        scores_list.append(float(entry["score"]))
                    except (TypeError, ValueError):
                        pass

            mean_ev = round(sum(scores_list) / len(scores_list), 4) if scores_list else _first_not_none(metrics, ev_name)
            ev_pass_rate = round((passed_ev / eval_count_ev) * 100, 2) if eval_count_ev > 0 else None
            evaluator_breakdown[ev_name] = {
                "evaluator": ev_name,
                "strategy": strategy_ev or "deterministic",
                "mean_score": mean_ev,
                "pass_rate": ev_pass_rate,
                "passed_count": passed_ev,
                "evaluated_count": eval_count_ev,
                "skipped_count": skipped_ev,
                "error_count": err_ev,
                "metric_status": _classify_metric_status(
                    mean_ev,
                    has_failures=(err_ev + skipped_ev) > 0,
                    all_failed=(eval_count_ev == 0 and (err_ev + skipped_ev) > 0),
                ),
            }

        all_errored = total_c > 0 and evaluated_c == 0
        avg_lat_val = metrics.get("avg_latency_ms")
        metric_status = {
            "pass_rate": _classify_metric_status(pass_rate_pct, has_failures=error_c > 0, all_failed=all_errored),
            "avg_latency_ms": _classify_metric_status(avg_lat_val, has_failures=error_c > 0, all_failed=all_errored),
            "tokens_per_second": _classify_metric_status(tps_val),
            "exact_match": _classify_metric_status(exact_match_score, has_failures=error_c > 0, all_failed=all_errored),
            "accuracy": _classify_metric_status(accuracy_score, has_failures=error_c > 0, all_failed=all_errored),
        }

        model_summaries.append({
            "model_id": m_id,
            "raw_model_id": raw_model_id,
            "resolved_model": params.get("resolved_model") or raw_model_id,
            "provider": params.get("provider") or model_meta.get("provider"),
            "name": m_id,
            "model_metadata": {
                **model_meta,
                "provider": params.get("provider") or model_meta.get("provider"),
                "resolved_model": params.get("resolved_model") or raw_model_id,
            },
            "generation_config": gen_cfg,
            "execution_metadata": exec_meta,
            "total_cases": total_c,
            "completed_cases": len(cases),
            "evaluated_cases": evaluated_c,
            "passed_cases": passed_c,
            "failed_cases": failed_c,
            "error_cases": error_c,
            "skipped_cases": skipped_c,
            "error_categories": metrics.get("error_categories") or {},
            "execution_success_rate": metrics.get("execution_success_rate"),
            "pass_rate": pass_rate_pct,
            "avg_latency_ms": avg_lat_val,
            "median_latency_ms": _first_not_none(metrics, "median_latency_ms", "p50_latency_ms"),
            "p95_latency_ms": metrics.get("p95_latency_ms"),
            "tokens_per_second": tps_val,
            "status": exp.status,
            "metric_status": metric_status,
            "evaluator_breakdown": evaluator_breakdown,
            "metrics": {
                **{k: v for k, v in metrics.items() if k not in ("total_cases", "passed_cases", "pass_rate", "avg_latency_ms")},
                "accuracy": accuracy_score,
                "exact_match": exact_match_score,
            },
        })

    # Overall totals calculated strictly from actual evaluated outcomes
    total_cases_count = sum(s["total_cases"] for s in model_summaries)
    completed_cases_count = sum(s["completed_cases"] for s in model_summaries)
    evaluated_cases_count = sum(s.get("evaluated_cases", s["completed_cases"]) for s in model_summaries)
    passed_cases_count = sum(s["passed_cases"] for s in model_summaries)
    failed_cases_count = sum(s["failed_cases"] for s in model_summaries)
    error_cases_count = sum(s.get("error_cases", 0) for s in model_summaries)
    skipped_cases_count = sum(s.get("skipped_cases", 0) for s in model_summaries)
    overall_pass_rate = (
        round((passed_cases_count / evaluated_cases_count) * 100, 2)
        if evaluated_cases_count > 0
        else None
    )
    latencies = [s["avg_latency_ms"] for s in model_summaries if s["avg_latency_ms"] is not None]
    overall_avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else None

    # Compute execution duration
    duration_ms = None
    if exec_rec and exec_rec.started_at and exec_rec.completed_at:
        duration_ms = round((exec_rec.completed_at - exec_rec.started_at).total_seconds() * 1000, 2)

    # Disagreement detection between multiple models on the same test prompt
    disagreements = []
    if len(model_names) >= 2:
        prompt_map: dict[str, dict[str, dict[str, Any]]] = {}
        for c in all_case_results:
            p_text = c.get("prompt", "").strip()
            prompt_map.setdefault(p_text, {})[c["model_id"]] = c

        for p_text, m_results in prompt_map.items():
            if len(m_results) >= 2:
                passed_states = {res.get("passed") for res in m_results.values()}
                outputs = {res.get("actual_output", "").strip() for res in m_results.values()}
                if len(passed_states) > 1 or len(outputs) > 1:
                    disagreements.append({
                        "prompt": p_text,
                        "results": {
                            m: {
                                "passed": res.get("passed"),
                                "output": res.get("actual_output"),
                                "latency_ms": res.get("latency_ms"),
                            }
                            for m, res in m_results.items()
                        },
                    })

    status_str = exec_rec.status if exec_rec else experiments[0].status

    first_params = json.loads(experiments[0].parameters_json or "{}")
    dataset_name_resolved = (
        first_params.get("dataset_name")
        or experiments[0].dataset_id
        or "Workflow Evaluation Dataset"
    )

    # Compatibility audit across multiple model summaries
    compatibility_warnings: list[str] = []
    if len(model_summaries) >= 2:
        dataset_sigs = {
            (s.get("execution_metadata") or {}).get("dataset_id")
            or (s.get("execution_metadata") or {}).get("dataset_name")
            for s in model_summaries
        }
        if len(dataset_sigs) > 1:
            compatibility_warnings.append("Models were evaluated on different datasets; direct score comparison may mislead.")
        evaluator_sigs = {
            tuple(sorted((s.get("evaluator_breakdown") or {}).keys()))
            for s in model_summaries
        }
        if len(evaluator_sigs) > 1:
            compatibility_warnings.append("Models used different evaluator sets; align evaluators before comparing aggregate scores.")
        gen_sigs = {
            json.dumps(
                {
                    k: v
                    for k, v in (s.get("generation_config") or {}).items()
                    if k != "timeout_seconds" and v is not None
                },
                sort_keys=True,
                default=str,
            )
            for s in model_summaries
        }
        if len(gen_sigs) > 1:
            compatibility_warnings.append("Models used differing decoding configurations (temperature, max_tokens, seed, or system_prompt).")
        incomplete_models = [s["model_id"] for s in model_summaries if s.get("status") != "COMPLETED"]
        if incomplete_models:
            compatibility_warnings.append(
                f"Non-completed or partial execution detected for: {', '.join(incomplete_models)}."
            )

    return {
        "id": execution_id,
        "execution_id": execution_id,
        "name": workflow_name,
        "status": status_str,
        "dataset_name": dataset_name_resolved,
        "models": model_names,
        "evaluators": sorted(all_evaluators),
        "compatibility": {
            "all_compatible": len(compatibility_warnings) == 0,
            "warnings": compatibility_warnings,
        },
        "total_cases": total_cases_count,
        "completed_cases": completed_cases_count,
        "evaluated_cases": evaluated_cases_count,
        "passed_cases": passed_cases_count,
        "failed_cases": failed_cases_count,
        "error_cases": error_cases_count,
        "skipped_cases": skipped_cases_count,
        "pass_rate": overall_pass_rate,
        "avg_latency_ms": overall_avg_lat,
        "total_duration_ms": duration_ms,
        "created_at": (exec_rec.started_at.isoformat() if exec_rec and exec_rec.started_at else experiments[0].created_at.isoformat()) if hasattr(experiments[0].created_at, "isoformat") else str(experiments[0].created_at or ""),
        "completed_at": (exec_rec.completed_at.isoformat() if exec_rec and exec_rec.completed_at else None),
        "model_summaries": model_summaries,
        "case_results": all_case_results,
        "disagreements": disagreements,
        "distribution": {
            "passed": passed_cases_count,
            "failed": failed_cases_count,
            "errors": error_cases_count,
            "skipped": skipped_cases_count or max(0, total_cases_count - completed_cases_count),
        },
    }


@router.post("/{execution_id}/cancel")
async def cancel_execution(execution_id: str) -> dict[str, Any]:
    scheduler = get_workflow_scheduler()
    success = scheduler.cancel_execution(execution_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"No active execution found for '{execution_id}' to cancel.")

    broadcaster = get_event_broadcaster()
    await broadcaster.broadcast(
        execution_id=execution_id,
        event_type="cancelled",
        message="Workflow execution cancelled by user request.",
    )

    try:
        from datetime import UTC, datetime
        async with get_db_context() as session:
            rec = await session.get(ExecutionRecord, execution_id)
            if rec:
                rec.status = "CANCELLED"
                rec.completed_at = datetime.now(UTC)
                await session.commit()
    except Exception:
        pass

    return {"success": True, "execution_id": execution_id, "status": "CANCELLED"}

