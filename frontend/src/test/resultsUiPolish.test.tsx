// @vitest-environment jsdom
import { describe, it, expect } from 'vitest';
import React from 'react';
import { renderToString } from 'react-dom/server';
import { EvaluationSummaryHeader } from '../components/results/EvaluationSummaryHeader';
import { MultiModelComparisonTable } from '../components/results/MultiModelComparisonTable';
import { TestCaseExplorer } from '../components/results/TestCaseExplorer';
import { TestCaseDetailModal } from '../components/results/TestCaseDetailModal';
import { AccuracyComparisonChart } from '../components/results/AccuracyComparisonChart';
import { EvaluationResultsData, TestCaseResult } from '../types/evaluationResults';

describe('Results Workspace UI Hierarchy & Edge States', () => {
  const sampleCases: TestCaseResult[] = [
    {
      case_id: 'ds-1-1',
      case_index: 1,
      model_id: 'llama3.2:latest',
      resolved_model: 'llama3.2:latest',
      provider: 'ollama',
      prompt: 'What is the capital of France?',
      expected_output: 'Paris',
      actual_output: 'The capital city of France is Paris.',
      passed: false,
      inference_status: 'completed',
      latency_ms: 42.5,
      prompt_tokens: 14,
      completion_tokens: 9,
      total_tokens: 23,
      tokens_per_second: 51.2,
      evaluators: {
        exact_match: {
          name: 'exact_match',
          strategy: 'deterministic',
          score: 0.0,
          passed: false,
          method: 'case_insensitive_exact_match',
          details: { reason: 'Expected "Paris"' },
        },
        relevance: {
          name: 'relevance',
          strategy: 'heuristic',
          score: 0.9,
          passed: true,
          method: 'prompt_response_relevance',
        },
      },
    },
    {
      case_id: 'ds-1-2',
      case_index: 2,
      model_id: 'llama3.2:3b',
      resolved_model: 'llama3.2:3b',
      provider: 'ollama',
      prompt: 'What is the capital of France?',
      expected_output: 'Paris',
      actual_output: '',
      passed: false,
      inference_status: 'error',
      latency_ms: null,
      tokens_per_second: null,
      error_message: 'Model inference failed: connection refused',
      evaluators: {
        exact_match: {
          name: 'exact_match',
          strategy: 'deterministic',
          score: null,
          passed: false,
          method: 'skipped_due_to_inference_error',
        },
      },
    },
  ];

  const sampleData: EvaluationResultsData = {
    id: 'exec-ui-1',
    execution_id: 'exec-ui-1',
    name: 'Multi-Model Teal Verification',
    status: 'COMPLETED_WITH_ERRORS',
    dataset_name: 'GeoMini',
    models: ['llama3.2:latest', 'llama3.2:3b'],
    evaluators: ['exact_match', 'relevance'],
    compatibility: {
      all_compatible: false,
      warnings: ['Models used differing decoding configurations (temperature).'],
    },
    total_cases: 2,
    completed_cases: 2,
    evaluated_cases: 1,
    passed_cases: 0,
    failed_cases: 1,
    error_cases: 1,
    skipped_cases: 0,
    pass_rate: 0.0,
    avg_latency_ms: 42.5,
    total_duration_ms: 210.0,
    model_summaries: [
      {
        model_id: 'llama3.2:latest',
        resolved_model: 'llama3.2:latest',
        provider: 'ollama',
        name: 'llama3.2:latest',
        generation_config: { temperature: 0.0, max_tokens: 64 },
        total_cases: 1,
        completed_cases: 1,
        evaluated_cases: 1,
        passed_cases: 0,
        failed_cases: 1,
        pass_rate: 0.0,
        avg_latency_ms: 42.5,
        tokens_per_second: 51.2,
        status: 'COMPLETED',
        metric_status: { pass_rate: 'genuine_zero', tokens_per_second: 'measured' },
        evaluator_breakdown: {
          exact_match: {
            evaluator: 'exact_match',
            strategy: 'deterministic',
            mean_score: 0.0,
            pass_rate: 0.0,
            passed_count: 0,
            evaluated_count: 1,
            skipped_count: 0,
            error_count: 0,
          },
          relevance: {
            evaluator: 'relevance',
            strategy: 'heuristic',
            mean_score: 0.9,
            pass_rate: 100.0,
            passed_count: 1,
            evaluated_count: 1,
            skipped_count: 0,
            error_count: 0,
          },
        },
        metrics: { exact_match: 0.0, accuracy: 0.0, relevance: 0.9 },
      },
      {
        model_id: 'llama3.2:3b',
        resolved_model: 'llama3.2:3b',
        provider: 'ollama',
        name: 'llama3.2:3b',
        generation_config: { temperature: 0.7 },
        total_cases: 1,
        completed_cases: 1,
        evaluated_cases: 0,
        passed_cases: 0,
        failed_cases: 0,
        error_cases: 1,
        pass_rate: null,
        avg_latency_ms: null,
        tokens_per_second: null,
        status: 'FAILED',
        metric_status: { pass_rate: 'failed', tokens_per_second: 'unavailable' },
        metrics: {},
      },
    ],
    case_results: sampleCases,
    disagreements: [],
    distribution: { passed: 0, failed: 1, skipped: 1 },
  };

const plain = (html: string) => html.replace(/<!-- -->/g, '');

  it('renders EvaluationSummaryHeader with error badge, models, evaluators, and genuine zero pass rate', () => {
    const html = plain(
      renderToString(
        React.createElement(EvaluationSummaryHeader, {
          data: sampleData,
          onBackToPlayground: () => {},
        })
      )
    );
    expect(html).toContain('Completed with Errors');
    expect(html).toContain('llama3.2:latest');
    expect(html).toContain('exact_match');
    expect(html).toContain('0.0%');
    expect(html).toContain('1 Errors');
  });

  it('renders MultiModelComparisonTable distinguishing Unavailable pass_rate from 0.0% and Config Differs', () => {
    const html = plain(
      renderToString(
        React.createElement(MultiModelComparisonTable, {
          modelSummaries: sampleData.model_summaries,
          compatibility: sampleData.compatibility,
        })
      )
    );
    expect(html).toContain('Config Differs');
    expect(html).toContain('Evaluator Breakdown');
    expect(html).toContain('0.0%');
    expect(html).toContain('Unavailable');
    expect(html).toContain('51.2 tok/s');
  });

  it('renders AccuracyComparisonChart cleanly for both 0% and 100%-failed unavailable runs', () => {
    const zeroHtml = plain(
      renderToString(
        React.createElement(AccuracyComparisonChart, {
          modelSummaries: [sampleData.model_summaries[0]],
        })
      )
    );
    expect(zeroHtml).toContain('Measured 0.0%');

    const failedHtml = plain(
      renderToString(
        React.createElement(AccuracyComparisonChart, {
          modelSummaries: [sampleData.model_summaries[1]],
        })
      )
    );
    expect(failedHtml).toContain('Accuracy Unavailable — All Inferences Failed');
  });

  it('renders TestCaseExplorer and TestCaseDetailModal with token usage and failure explanations', () => {
    const explorerHtml = plain(
      renderToString(
        React.createElement(TestCaseExplorer, {
          cases: sampleCases,
          models: sampleData.models,
          evaluators: sampleData.evaluators,
          onSelectCase: () => {},
        })
      )
    );
    expect(explorerHtml).toContain('exact_match: 0.00');
    expect(explorerHtml).toContain('relevance: 0.90');
    expect(explorerHtml).toContain('connection refused');

    const modalHtml = plain(
      renderToString(
        React.createElement(TestCaseDetailModal, {
          testCase: sampleCases[0],
          onClose: () => {},
        })
      )
    );
    expect(modalHtml).toContain('Why This Case Failed');
    expect(modalHtml).toContain('14 in / 9 out');
    expect(modalHtml).toContain('deterministic');
  });
});
