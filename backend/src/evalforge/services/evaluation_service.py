"""Evaluation application service orchestrating runs, execution, and cancellation."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.evalforge.core.errors import (
    DataValidationError,
    NotFoundError,
)
from src.evalforge.core.logging import get_logger
from src.evalforge.evaluators.aggregator import (
    aggregate_scorecard,
    is_genuine_zero_score,
)
from src.evalforge.experiments.case_runner import CaseRunner
from src.evalforge.experiments.concurrency import BoundedConcurrencyPool
from src.evalforge.experiments.lifecycle import get_lifecycle_coordinator
from src.evalforge.experiments.snapshot import DatasetSnapshot, create_dataset_snapshot
from src.evalforge.providers.adapter_factory import resolve_provider_name
from src.evalforge.providers.registry import get_provider_registry
from src.evalforge.schemas.evaluation import EvaluationConfig, EvaluationCreateRequest
from src.evalforge.storage.database import get_session_factory
from src.evalforge.storage.models.evaluation import CaseResult, EvaluationRun
from src.evalforge.storage.repositories.dataset_repo import DatasetRepository
from src.evalforge.storage.repositories.evaluation_repo import EvaluationRepository

logger = get_logger("evalforge.services.evaluation")


class EvaluationService:
    """Orchestrates evaluation run lifecycle, bounded execution, and result aggregation."""

    def __init__(
        self,
        session: AsyncSession | None = None,
        eval_repo: EvaluationRepository | None = None,
        dataset_repo: DatasetRepository | None = None,
        registry: Any | None = None,
    ):
        self.session = session
        self.eval_repo = eval_repo or (EvaluationRepository(session) if session else None)
        self.dataset_repo = dataset_repo or (DatasetRepository(session) if session else None)
        self.registry = registry or get_provider_registry()
        self.coordinator = get_lifecycle_coordinator()

    async def create_and_start_run(self, request: EvaluationCreateRequest) -> EvaluationRun:
        """Create a persistent evaluation run and launch execution in the background."""
        # Validate dataset
        dataset = await self.dataset_repo.get_with_cases(request.dataset_id)
        if not dataset:
            raise NotFoundError("Dataset", request.dataset_id)

        if not dataset.test_cases:
            raise DataValidationError(f"Dataset '{dataset.name}' has no test cases to evaluate.")

        # Validate model identifier
        if not request.model_id or not request.model_id.strip():
            raise DataValidationError("Target model identifier must be specified.")

        # Validate provider via centralized adapter resolution
        provider_name = resolve_provider_name(request.model_id, provider_name=request.provider)
        provider = self.registry.get(provider_name)

        config = (request.config or EvaluationConfig()).model_copy(deep=True)
        # For local Ollama inference, constrain concurrency to prevent resource thrashing
        if provider_name == "ollama" and config.concurrency > 2:
            config.concurrency = 1

        evaluators_list = list(request.evaluators) if request.evaluators else list(config.metrics)
        comparison_config = {
            key: value
            for key, value in config.model_dump().items()
            if key not in {"concurrency", "timeout_seconds"}
        }
        pre_config_payload = {
            "dataset_id": str(dataset.id),
            "dataset_version": getattr(dataset, "version", 1),
            "config": comparison_config,
            "evaluators": sorted(evaluators_list),
            "max_cases": request.max_cases,
        }
        pre_config_fingerprint = hashlib.sha256(
            json.dumps(pre_config_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

        # Prevent rapid duplicate submissions only when model, provider, dataset, and config match
        duplicate = None
        if hasattr(self.eval_repo, "find_recent_duplicate"):
            import inspect

            try:
                dup_call = self.eval_repo.find_recent_duplicate(
                    request.model_id,
                    dataset.id,
                    within_seconds=5,
                    config_fingerprint=pre_config_fingerprint,
                    provider=provider_name,
                )
            except TypeError:
                dup_call = self.eval_repo.find_recent_duplicate(
                    request.model_id, dataset.id, within_seconds=5
                )

            if inspect.isawaitable(dup_call):
                duplicate = await dup_call
            elif isinstance(dup_call, EvaluationRun):
                duplicate = dup_call

        if duplicate:
            logger.info(
                "Duplicate evaluation request throttled for model '%s' and dataset '%s' (reusing %s)",
                request.model_id,
                dataset.id,
                duplicate.id,
            )
            return duplicate

        # Enforce model readiness and local installation check for Ollama
        if provider_name == "ollama" and hasattr(provider, "check_model_readiness"):
            try:
                readiness = await provider.check_model_readiness(request.model_id)
                if not readiness.get("ready"):
                    remediation = (
                        readiness.get("remediation_hint")
                        or f"Model '{request.model_id}' is not installed locally. Run `ollama pull {request.model_id}` to install."
                    )
                    raise DataValidationError(remediation)
            except DataValidationError:
                raise
            except Exception as exc:
                logger.warning("Model readiness pre-flight check bypassed due to: %s", exc)

        # Freeze dataset snapshot for immutable evaluation
        snapshot = create_dataset_snapshot(dataset)
        if request.max_cases and request.max_cases > 0 and request.max_cases < len(snapshot.cases):
            snapshot.cases = snapshot.cases[:request.max_cases]
            snapshot.total_cases = len(snapshot.cases)

        config_payload = {
            "dataset_snapshot_hash": snapshot.snapshot_hash,
            "dataset_version": snapshot.version,
            "config": comparison_config,
            "evaluators": sorted(evaluators_list),
        }
        config_fingerprint = hashlib.sha256(
            json.dumps(config_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

        run_name = request.name or f"{dataset.name} — {request.model_id}"

        # Create evaluation record with persistent metadata and lifecycle tracking
        run_config = config.model_dump()
        run_config["lifecycle_stage"] = "queued"
        run_config["created_at_iso"] = datetime.now(UTC).isoformat()
        run_config["requested_model_id"] = request.model_id
        run_config["dataset"] = {
            "id": str(dataset.id),
            "name": dataset.name,
            "version": snapshot.version,
            "snapshot_hash": snapshot.snapshot_hash,
            "total_cases": snapshot.total_cases,
        }
        if request.models:
            run_config["comparison_models"] = request.models
        run_config["evaluators"] = evaluators_list
        run_config["config_fingerprint"] = config_fingerprint
        run_config["request_config_fingerprint"] = pre_config_fingerprint
        fingerprint_payload = {
            **config_payload,
            "model_id": request.model_id,
            "provider": provider_name,
        }
        run_config["run_fingerprint"] = hashlib.sha256(
            json.dumps(fingerprint_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        run_config["execution_metadata"] = {
            "requested_model": request.model_id,
            "resolved_provider": provider_name,
            "dataset_id": str(dataset.id),
            "dataset_name": dataset.name,
            "dataset_version": snapshot.version,
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "timeout_seconds": config.timeout_seconds,
            "evaluators": list(evaluators_list),
            "created_at": run_config["created_at_iso"],
        }

        run = EvaluationRun(
            name=run_name,
            model_id=request.model_id,
            provider=provider_name,
            dataset_id=dataset.id,
            dataset_name=dataset.name,
            status="queued",
            total_cases=len(snapshot.cases),
        )
        run.config = run_config
        await self.eval_repo.add(run)
        if self.session is not None:
            # Persist the run before the background task starts so it can always
            # observe the record it is responsible for updating.
            await self.session.commit()

        # Launch execution as background task
        asyncio.create_task(
            self._execute_evaluation_task(
                run.id, snapshot, request.model_id, provider_name, config
            )
        )

        return run

    @staticmethod
    async def _execute_evaluation_task(
        evaluation_id: str,
        snapshot: DatasetSnapshot,
        model_id: str,
        provider_name: str,
        config: EvaluationConfig,
    ) -> None:
        """Isolated background runner executing test cases with an independent database session."""
        session_factory = get_session_factory()
        coordinator = get_lifecycle_coordinator()
        cancel_event = coordinator.register_run(evaluation_id)

        async with session_factory() as session:
            repo = EvaluationRepository(session)
            existing = await repo.get(evaluation_id)
            if existing is not None and existing.status == "cancelled":
                coordinator.unregister_run(evaluation_id)
                return
            await repo.update_status(evaluation_id, "running")
            await session.commit()

        provider = get_provider_registry().get(provider_name)
        runner = CaseRunner(provider=provider, model_id=model_id, config=config)
        pool = BoundedConcurrencyPool(max_concurrency=config.concurrency)

        try:
            # Execute cases with bounded concurrency
            case_results: list[CaseResult] = await pool.map(
                lambda case: runner.execute_case(case, evaluation_id),
                snapshot.cases,
                cancellation_event=cancel_event,
            )

            # Check if cancelled during run
            if cancel_event.is_set():
                async with session_factory() as session:
                    async with session.begin():
                        repo = EvaluationRepository(session)
                        run = await repo.get(evaluation_id)
                        if run:
                            run.status = "cancelled"
                            run.completed_cases = len(case_results)
                            run.completed_at = datetime.now(UTC)
                            if case_results:
                                partial_scorecard = aggregate_scorecard(case_results)
                                run.pass_rate = partial_scorecard.pass_rate
                                run.passed_cases = partial_scorecard.passed_cases
                                run.failed_cases = partial_scorecard.failed_cases
                                run.avg_latency_ms = partial_scorecard.avg_latency_ms
                                metrics_payload = partial_scorecard.model_dump()
                                metrics_payload["is_genuine_zero"] = is_genuine_zero_score(partial_scorecard)
                                run.summary_metrics = metrics_payload
                                await repo.add_case_results(evaluation_id, case_results)
                logger.info("Evaluation '%s' cancelled; saved %d partial case results", evaluation_id, len(case_results))
                return

            # Compute aggregate scorecard
            scorecard = aggregate_scorecard(case_results)

            async with session_factory() as session:
                async with session.begin():
                    repo = EvaluationRepository(session)
                    run = await repo.get(evaluation_id)
                    if not run:
                        return
                    if run.status == "cancelled":
                        # Cancellation was requested while the final batch was
                        # completing; never upgrade a cancelled run to completed.
                        run.completed_cases = scorecard.completed_cases
                        run.passed_cases = scorecard.passed_cases
                        run.failed_cases = scorecard.failed_cases
                        run.completed_at = datetime.now(UTC)
                        await repo.add_case_results(evaluation_id, case_results)
                        logger.info(
                            "Evaluation '%s' honoured cancellation requested during completion.",
                            evaluation_id,
                        )
                        return
                    if scorecard.total_cases == 0:
                        run.status = "completed"
                        run.pass_rate = None
                        run.avg_latency_ms = None
                    elif scorecard.passed_cases == 0 and scorecard.error_count == scorecard.total_cases:
                        run.status = "failed"
                        run.error_message = run.error_message or "All test cases failed due to model inference errors or timeouts."
                        run.pass_rate = None
                        run.avg_latency_ms = None
                    elif scorecard.error_count > 0:
                        run.status = "completed_with_errors"
                        run.pass_rate = scorecard.pass_rate
                        run.avg_latency_ms = scorecard.avg_latency_ms
                    else:
                        run.status = "completed"
                        run.pass_rate = scorecard.pass_rate
                        run.avg_latency_ms = scorecard.avg_latency_ms
                    run.completed_cases = scorecard.completed_cases
                    run.passed_cases = scorecard.passed_cases
                    run.failed_cases = scorecard.failed_cases

                    metrics_payload = scorecard.model_dump()
                    metrics_payload["is_genuine_zero"] = is_genuine_zero_score(scorecard)
                    run.summary_metrics = metrics_payload
                    run.completed_at = datetime.now(UTC)

                    await repo.add_case_results(evaluation_id, case_results)

            logger.info(
                "Evaluation '%s' finished with pass rate %.2f", evaluation_id, scorecard.pass_rate
            )

        except Exception as exc:
            logger.exception("Evaluation '%s' execution failed: %s", evaluation_id, exc)
            async with session_factory() as session:
                repo = EvaluationRepository(session)
                await repo.update_status(evaluation_id, "failed", error_message=str(exc))
                await session.commit()

        finally:
            coordinator.unregister_run(evaluation_id)

    async def get_evaluation(self, evaluation_id: str) -> EvaluationRun:
        """Fetch evaluation run metadata."""
        return await self.eval_repo.get_or_fail(evaluation_id, "EvaluationRun")

    async def get_evaluation_with_results(self, evaluation_id: str) -> EvaluationRun:
        """Fetch evaluation run with all case-level results."""
        run = await self.eval_repo.get_with_results(evaluation_id)
        if not run:
            raise NotFoundError("EvaluationRun", evaluation_id)
        return run

    async def list_evaluations(
        self,
        status: str | None = None,
        model_id: str | None = None,
        dataset_id: str | None = None,
        query: str | None = None,
        offset: int = 0,
        limit: int = 50,
        sort_by: str = "created_at",
        sort_order: str = "desc",
    ) -> tuple[list[EvaluationRun], int]:
        """List evaluations filtered by status, model, dataset, or query, returning matching runs and total count."""
        return await self.eval_repo.list_evaluations(
            status=status,
            model_id=model_id,
            dataset_id=dataset_id,
            query=query,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    async def cancel_evaluation(self, evaluation_id: str) -> EvaluationRun:
        """Cancel an in-flight evaluation run."""
        run = await self.get_evaluation(evaluation_id)
        if run.status in ("completed", "completed_with_errors", "failed", "cancelled"):
            return run

        self.coordinator.cancel_run(evaluation_id)
        await self.eval_repo.update_status(evaluation_id, "cancelled")
        run.status = "cancelled"
        return run
