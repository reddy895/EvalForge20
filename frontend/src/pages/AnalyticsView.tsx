import React from 'react';
import { useAnalyticsData } from '../hooks/useAnalyticsData';
import { CommitActivityHeatmap } from '../charts/CommitActivityHeatmap';
import { ReliabilityAuditChart } from '../charts/ReliabilityAuditChart';
import { AccuracyQualityChart } from '../charts/AccuracyQualityChart';
import { LatencyComparisonChart } from '../charts/LatencyComparisonChart';
import { EfficiencyMetricsChart } from '../charts/EfficiencyMetricsChart';
import { ModelEfficiencyChart } from '../charts/ModelEfficiencyChart';
import { HistoricalTrendsChart } from '../charts/HistoricalTrendsChart';

export const AnalyticsView: React.FC = () => {
  const { overview, commits, leaderboard, efficiency, trends, loading, error, reload } = useAnalyticsData();

  if (loading) {
    return (
      <div className="p-8 text-center text-slate-500 text-xs font-mono">
        Loading persisted analytics telemetry...
      </div>
    );
  }

  if (error || !overview) {
    return (
      <div className="p-8 text-center space-y-3 bg-white border border-slate-200 rounded-xl m-6">
        <p className="text-sm text-rose-600 font-medium">
          Failed to load analytics: {error || 'No overview data'}
        </p>
        <button
          onClick={reload}
          className="px-4 py-1.5 rounded-lg bg-teal-600 hover:bg-teal-700 text-white text-xs font-medium cursor-pointer"
        >
          Retry
        </button>
      </div>
    );
  }

  const qualityData = leaderboard.map((l: any) => {
    const rawPassRate =
      l.pass_rate_percent !== undefined && l.pass_rate_percent !== null
        ? Number(l.pass_rate_percent)
        : l.quality_score !== undefined && l.quality_score !== null
        ? Number(l.quality_score)
        : l.pass_rate !== undefined && l.pass_rate !== null
        ? Number(l.pass_rate) * (Number(l.pass_rate) <= 1 ? 100 : 1)
        : 0;
    return {
      modelName: l.model_name || l.model_id,
      accuracy: Number(rawPassRate.toFixed(1)),
      passedCount: l.passed_cases || 0,
      totalCount: l.sample_count || l.total_cases || 0,
    };
  });

  const latencyData = leaderboard
    .filter(
      (l: any) =>
        (l.median_latency_ms !== null && l.median_latency_ms !== undefined && l.median_latency_ms > 0) ||
        (l.avg_latency_ms !== null && l.avg_latency_ms !== undefined && l.avg_latency_ms > 0)
    )
    .map((l: any) => {
      const med = l.median_latency_ms !== null && l.median_latency_ms !== undefined ? l.median_latency_ms : l.avg_latency_ms;
      const p95 = l.p95_latency_ms !== null && l.p95_latency_ms !== undefined ? l.p95_latency_ms : med;
      return {
        modelName: l.model_name || l.model_id,
        medianMs: Number(med.toFixed(1)),
        p95Ms: Number(p95.toFixed(1)),
      };
    });

  const efficiencyData = efficiency.map((e: any) => ({
    modelName: e.model_name || e.model_id,
    tokensPerSecond: e.tokens_per_second ? Number(e.tokens_per_second.toFixed(1)) : null,
    avgLatencyMs: e.avg_latency_ms ?? null,
    avgDurationSec: Number(((e.total_duration_ms || e.avg_latency_ms || 0) / 1000).toFixed(2)),
    efficiencyScore:
      e.efficiency_score !== undefined && e.efficiency_score !== null
        ? Number(e.efficiency_score.toFixed(1))
        : e.tokens_per_second && e.avg_latency_ms
        ? Number((e.tokens_per_second / (e.avg_latency_ms / 1000)).toFixed(1))
        : null,
  }));

  const trendPoints = trends.map((t: any) => {
    const rawRate =
      t.pass_rate_percent !== undefined && t.pass_rate_percent !== null
        ? Number(t.pass_rate_percent)
        : t.pass_rate !== undefined && t.pass_rate !== null
        ? Number(t.pass_rate) * (Number(t.pass_rate) <= 1 ? 100 : 1)
        : 0;
    const rawLat = t.latency_ms !== undefined && t.latency_ms !== null ? t.latency_ms : t.avg_latency_ms;
    return {
      date: t.date || (t.timestamp ? new Date(t.timestamp).toLocaleTimeString() : 'Recent'),
      passRate: Number(rawRate.toFixed(1)),
      latencyMs: rawLat !== null && rawLat !== undefined ? Number(Number(rawLat).toFixed(1)) : 0,
    };
  });

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      {/* Top Telemetry KPI Bar */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="p-4 bg-white rounded-xl border border-slate-200 shadow-2xs">
          <p className="text-xs font-medium text-slate-500">Total Providers</p>
          <p className="text-xl font-bold font-mono text-slate-900 mt-1">{overview.total_providers}</p>
        </div>
        <div className="p-4 bg-white rounded-xl border border-slate-200 shadow-2xs">
          <p className="text-xs font-medium text-slate-500">Catalog Models</p>
          <p className="text-xl font-bold font-mono text-slate-900 mt-1">{overview.total_models}</p>
        </div>
        <div className="p-4 bg-white rounded-xl border border-slate-200 shadow-2xs">
          <p className="text-xs font-medium text-slate-500">Overall Pass Rate</p>
          <p className="text-xl font-bold font-mono text-teal-600 mt-1">{overview.overall_pass_rate_percent}%</p>
        </div>
        <div className="p-4 bg-white rounded-xl border border-slate-200 shadow-2xs">
          <p className="text-xs font-medium text-slate-500">Mean Response Latency</p>
          <p className="text-xl font-bold font-mono text-slate-900 mt-1">
            {overview.average_latency_ms > 0 ? `${overview.average_latency_ms} ms` : 'Unavailable'}
          </p>
        </div>
      </div>

      {/* Grid of Empirical Accuracy & Latency 2D Bar Charts */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <AccuracyQualityChart data={qualityData} />
        <LatencyComparisonChart records={latencyData} />
      </div>

      {/* Grid of Throughput & Efficiency 2D Bar Charts */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <EfficiencyMetricsChart rows={efficiencyData} />
        <ModelEfficiencyChart rows={efficiencyData} />
      </div>

      {/* Reliability Execution Breakdown & Historical Trends */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <ReliabilityAuditChart
          completedRuns={overview.completed_runs}
          failedRuns={overview.failed_runs}
          timeoutRuns={0}
          reliabilityRate={overview.overall_reliability_percent}
        />
        <HistoricalTrendsChart points={trendPoints} />
      </div>

      {/* Git Commit Verification Heatmap */}
      {commits && <CommitActivityHeatmap data={commits} />}
    </div>
  );
};

