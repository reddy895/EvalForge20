# EvalForge20 — Evaluation Pipeline Audit Report

## 1. Scope of Audit
End-to-end trace of the evaluation pipeline across:
1. Frontend canvas selection & drag-and-drop (`NodeLibrarySidebar.tsx`, `PlaygroundView.tsx`)
2. Graph serialization & request payloads (`graphSerialization.ts`)
3. Execution & evaluation APIs (`/api/executions`, `/api/v1/evaluations`)
4. Execution orchestration (`WorkflowExecutor`, `EngineRegistry`, `EvaluationService`, `CaseRunner`)
5. Provider routing & adapters (`ProviderRegistry`, `OllamaProvider`, `OpenAICompatibleProvider`, `MockProvider`)
6. Evaluators & metric aggregation (`evaluators/*`, `aggregator.py`, `executions.py`)
7. Persistence & analytics views (`ExperimentRepository`, `EvaluationRepository`, `AnalyticsView.tsx`, `EvaluationResultsWorkspace.tsx`)

---

## 2. Root Causes Identified

### Root Cause 1: Model Identifier Corruption in Canvas Drag-and-Drop (`frontend/src/components/canvas/NodeLibrarySidebar.tsx` & `PlaygroundView.tsx`)
- `PlaygroundView.tsx` fetches both `/api/ollama/status` and `/api/models` in `useEffect`, causing a race condition overwriting `installedModels`.
- When `/api/models` resolves, items have display `name` (e.g. `"Llama 3.2 3B Instruct"`) distinct from `model_identifier` (`"llama3.2:3b"`).
- `NodeLibrarySidebar.tsx` sets `model_identifier: m.name` on drag start, drops `provider` and `is_installed`, and labels every catalog model `"Installed"`.

### Root Cause 2: `ProviderRegistry.resolve_model_provider` Routing Mismatch (`backend/src/evalforge/providers/registry.py`)
- `resolve_model_provider("mock-llama-3.1-8b")` evaluates substring matches (`"llama"`, `"qwen"`, `"mistral"`) **before** checking `mock` prefixes, routing `mock-llama-*`, `mock-qwen-*`, and `mock-mistral-*` to Ollama instead of `MockProvider`.
- `WorkflowExecutor.execute_workflow` calls `resolve_model_provider(model_id)` directly and ignores `target.provider_name` extracted by `EngineRegistry`.

### Root Cause 3: Hardcoded Generation Parameters & Dropped Config (`backend/src/evalforge/engine/executor.py` & `registry.py`)
- `ModelExecutionTarget` omits `temperature`, `max_tokens`, `top_p`, `seed`, `context_length`, `system_prompt`, `timeout_seconds`, and evaluator configuration (`threshold`, `max_latency_ms`, `rubric`).
- `WorkflowExecutor.execute_workflow` hardcodes `InferenceRequest(model=model_id, prompt=record.input, temperature=0.0)` and `timeout=60.0` regardless of node settings, erasing configuration differences across models.
- `CustomNodes.tsx` displays hardcoded `"Temperature: 0.0 · Greedy"` on all Model nodes.

### Root Cause 4: Inference Failures Masked as Valid 0% Completed Evaluations (`executor.py`)
- When Ollama returns 404 (`Model 'qwen2.5:1.5b' is not installed in ollama`) or times out:
  - `WorkflowExecutor` still passes `prediction=""` to accuracy/match evaluators, recording `score=0.0, passed=False`.
  - `WorkflowExecutor` averages the HTTP 404 error duration (`~6 ms`) or timeout (`60000 ms`) into `avg_latency_ms`.
  - `WorkflowExecutor` marks both `ExperimentRecord` and `ExecutionRecord` as `"COMPLETED"`, making missing-model or daemon failures indistinguishable from genuine 0% accuracy.

### Root Cause 5: Missing Telemetry & Dataset Attribution (`executor.py` & `executions.py`)
- `WorkflowExecutor` omits `tokens_per_second`, `token_usage` (`prompt_tokens`, `completion_tokens`, `total_tokens`), `load_duration_ms`, and per-case timestamps (`started_at`, `completed_at`).
- `WorkflowExecutor` omits `dataset_id` when calling `ExperimentRepository.create(...)`, leaving `dataset_name` as `"Workflow Evaluation Dataset"`.
- `api/routes/executions.py` uses truthy fallback `metrics.get("accuracy") or ...` which treats a genuine `0.0` score as missing.
- Multi-model node runs keyed solely by `model_id` collide when two nodes evaluate distinct configurations of the same model identifier.

### Root Cause 6: Evaluator Strategy & Registration Gaps (`engine/registry.py`, `evaluators/*`)
- `semantic_similarity` is missing from `EngineRegistry.resolve_evaluator` and `/api/evaluators`, silently falling back to `NormalizedAccuracyEvaluator`.
- `FaithfulnessEvaluator` scores `0.0` when `context` is absent rather than distinguishing missing evidence.
- `INITIAL_NODES` in `PlaygroundView.tsx` defaults to `qwen2.5:1.5b` (not installed locally on systems with `llama3.2:latest`) paired with strict `exact_match` on conversational prompts (`"What is the capital city of France?"` -> expected `"Paris"`, model replies `"The capital city of France is Paris."`), producing uniform 0% across models.

### Root Cause 7: Frontend Data Mapping Bugs
- `ModelsView.tsx` `handleRefresh` expects `data.models` from `POST /api/models/refresh` which only returns `{success, total_models, refreshed_at}`, wiping the rendered model list.
- `BenchmarksView.tsx` reads `suite.sample_count` and `suite.default_evaluator` instead of `suite.cases_count` and `suite.default_evaluators`.
- `AnalyticsView.tsx` multiplies `pass_rate_percent` (`0-100`) by `100` and reads mismatched latency keys.
