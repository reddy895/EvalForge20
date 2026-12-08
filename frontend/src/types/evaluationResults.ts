/**
 * Comprehensive TypeScript types for the dedicated Evaluation Results workspace.
 */

export interface EvaluatorBreakdownItem {
  evaluator: string;
  strategy: string;
  mean_score: number | null;
  pass_rate: number | null;
  passed_count: number;
  evaluated_count: number;
  skipped_count: number;
  error_count: number;
  metric_status?: string;
}

export interface RunCompatibilitySummary {
  all_compatible: boolean;
  warnings: string[];
}

export interface ModelSummaryMetadata {
  display_name?: string;
  provider?: string | null;
  resolved_model?: string | null;
  parameter_size?: string | null;
  quantization?: string | null;
  family?: string | null;
  is_installed?: boolean | null;
  node_id?: string | null;
}

export interface ModelSummary {
  model_id: string;
  raw_model_id?: string;
  resolved_model?: string | null;
  provider?: string | null;
  name: string;
  model_metadata?: ModelSummaryMetadata;
  generation_config?: Record<string, unknown>;
  total_cases: number;
  completed_cases: number;
  evaluated_cases?: number;
  passed_cases: number;
  failed_cases: number;
  error_cases?: number;
  skipped_cases?: number;
  error_categories?: Record<string, number>;
  execution_success_rate?: number | null;
  pass_rate: number | null; // percentage 0 - 100 or null when unavailable/all-failed
  avg_latency_ms: number | null;
  median_latency_ms?: number | null;
  p95_latency_ms?: number | null;
  tokens_per_second?: number | null;
  status: string;
  metric_status?: Record<string, 'measured' | 'genuine_zero' | 'unavailable' | 'failed' | string>;
  evaluator_breakdown?: Record<string, EvaluatorBreakdownItem>;
  metrics: Record<string, number | null | undefined>;
}

export interface EvaluatorScoreDetail {
  name?: string;
  evaluator_id?: string;
  strategy?: string;
  version?: string;
  config?: Record<string, unknown>;
  score?: number | null;
  passed?: boolean;
  method?: string;
  details?: Record<string, unknown>;
}

export interface TestCaseResult {
  case_id: string;
  case_index?: number;
  model_id: string;
  raw_model_id?: string;
  resolved_model?: string;
  provider?: string;
  prompt: string;
  expected_output?: string | null;
  actual_output?: string | null;
  passed: boolean;
  inference_status?: 'completed' | 'error' | 'timeout' | string;
  inference_started_at?: string;
  inference_completed_at?: string;
  latency_ms?: number | null;
  error_latency_ms?: number | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  total_tokens?: number | null;
  tokens_per_second?: number | null;
  eval_duration_ms?: number | null;
  load_duration_ms?: number | null;
  telemetry_available?: boolean;
  assertion_type?: string;
  evaluators?: Record<string, EvaluatorScoreDetail>;
  metrics?: Record<string, unknown>;
  error_message?: string | null;
  scoring_error?: string | null;
  created_at?: string;
}

export interface DisagreementResult {
  passed?: boolean;
  output?: string;
  latency_ms?: number;
}

export interface DisagreementItem {
  prompt: string;
  results: Record<string, DisagreementResult>;
}

export interface EvaluationDistribution {
  passed: number;
  failed: number;
  skipped: number;
}

export interface EvaluationResultsData {
  id: string;
  execution_id: string;
  name: string;
  status: 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELLED' | string;
  dataset_name: string;
  models: string[];
  evaluators: string[];
  compatibility?: RunCompatibilitySummary;
  total_cases: number;
  completed_cases: number;
  evaluated_cases?: number;
  passed_cases: number;
  failed_cases: number;
  error_cases?: number;
  skipped_cases?: number;
  pass_rate: number | null;
  avg_latency_ms: number | null;
  median_latency_ms?: number | null;
  p95_latency_ms?: number | null;
  tokens_per_second?: number | null;
  total_duration_ms?: number | null;
  created_at?: string | null;
  completed_at?: string | null;
  error_message?: string | null;
  model_summaries: ModelSummary[];
  case_results: TestCaseResult[];
  disagreements: DisagreementItem[];
  distribution: EvaluationDistribution;
}

export interface LiveExecutionProgress {
  stage: string;
  current_model?: string | null;
  current_evaluator?: string | null;
  completed_steps: number;
  total_steps: number;
  progress_percentage: number;
  elapsed_time_seconds: number;
  logs: string[];
  error?: string | null;
}

