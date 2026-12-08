import React from 'react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Cell,
} from 'recharts';
import { Target, AlertCircle } from 'lucide-react';
import { ModelSummary } from '../../types/evaluationResults';

interface AccuracyComparisonChartProps {
  modelSummaries: ModelSummary[];
}

export const AccuracyComparisonChart: React.FC<AccuracyComparisonChartProps> = ({
  modelSummaries,
}) => {
  if (!modelSummaries || modelSummaries.length === 0) {
    return (
      <div className="bg-white rounded-xl border border-slate-200 p-6 flex flex-col items-center justify-center text-center min-h-[280px]">
        <AlertCircle className="w-8 h-8 text-slate-300 mb-2" />
        <h4 className="text-sm font-semibold text-slate-700">No Accuracy Data Available</h4>
        <p className="text-xs text-slate-500 max-w-sm mt-1">
          Accuracy calculations will appear here once model evaluation completes.
        </p>
      </div>
    );
  }

  const chartData = modelSummaries.map((m) => {
    const accuracyVal =
      m.metrics.accuracy !== undefined && m.metrics.accuracy !== null
        ? Number((m.metrics.accuracy * (m.metrics.accuracy <= 1.0 ? 100 : 1)).toFixed(1))
        : m.pass_rate !== null && m.pass_rate !== undefined
        ? Number(m.pass_rate.toFixed(1))
        : null;

    return {
      name: m.name || m.model_id,
      model_id: m.model_id,
      accuracy: accuracyVal ?? 0,
      hasValue: accuracyVal !== null,
      passed: m.passed_cases,
      total: m.total_cases,
      status: m.status,
    };
  });

  const allUnavailable = chartData.every((d) => !d.hasValue);
  const allGenuineZero = !allUnavailable && chartData.every((d) => d.hasValue && d.accuracy === 0);
  const BAR_COLORS = ['#0D9488', '#0284C7', '#0F766E', '#0369A1', '#14B8A6'];

  return (
    <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-2xs">
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-2">
          <div className="w-7 h-7 rounded-lg bg-teal-50 text-teal-600 flex items-center justify-center">
            <Target className="w-4 h-4" />
          </div>
          <div>
            <h3 className="text-sm font-bold text-slate-900">Overall Accuracy Comparison</h3>
            <p className="text-[11px] text-slate-500">Evaluated test case success rate across models</p>
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          {allUnavailable && (
            <span className="text-[11px] font-medium px-2 py-0.5 bg-rose-50 text-rose-700 rounded border border-rose-200">
              Unavailable (Failed)
            </span>
          )}
          {allGenuineZero && (
            <span className="text-[11px] font-medium px-2 py-0.5 bg-amber-50 text-amber-700 rounded border border-amber-200">
              Measured 0.0%
            </span>
          )}
          <span className="text-xs font-semibold px-2 py-0.5 bg-slate-100 text-slate-600 rounded">
            {modelSummaries.length} {modelSummaries.length === 1 ? 'Model' : 'Models'}
          </span>
        </div>
      </div>

      {allUnavailable ? (
        <div className="p-8 text-center bg-slate-50 rounded-lg border border-slate-100">
          <p className="text-xs font-medium text-slate-700">Accuracy Unavailable — All Inferences Failed</p>
          <p className="text-[11px] text-slate-500 max-w-md mx-auto mt-1">
            No test cases completed inference successfully. Unavailable runs are kept separate from genuine 0% accuracy scores.
          </p>
        </div>
      ) : (
        <div className="h-64 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart
              data={chartData}
              margin={{ top: 15, right: 20, left: 0, bottom: 25 }}
            >
              <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#F1F5F9" />
              <XAxis
                dataKey="name"
                stroke="#64748B"
                fontSize={11}
                tickLine={false}
                axisLine={{ stroke: '#E2E8F0' }}
                interval={0}
                tick={{ fill: '#334155', fontWeight: 500 }}
              />
              <YAxis
                stroke="#64748B"
                fontSize={11}
                domain={[0, 100]}
                tickLine={false}
                axisLine={{ stroke: '#E2E8F0' }}
                tickFormatter={(v) => `${v}%`}
              />
              <Tooltip
                content={({ active, payload }) => {
                  if (active && payload && payload.length) {
                    const d = payload[0].payload;
                    return (
                      <div className="bg-slate-900 text-white text-xs rounded-lg p-2.5 shadow-lg border border-slate-800">
                        <div className="font-semibold text-slate-200 mb-1">{d.name}</div>
                        <div className="flex items-center gap-2 text-slate-300">
                          <span>Accuracy:</span>
                          <span className="font-bold text-teal-400">
                            {d.hasValue ? `${d.accuracy}%` : 'Unavailable (Failed)'}
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-400 mt-0.5">
                          {d.passed} / {d.total} cases passed
                        </div>
                      </div>
                    );
                  }
                  return null;
                }}
              />
              <Bar dataKey="accuracy" radius={[6, 6, 0, 0]} maxBarSize={56} minPointSize={2}>
                {chartData.map((d, index) => (
                  <Cell
                    key={`cell-${index}`}
                    fill={d.hasValue ? BAR_COLORS[index % BAR_COLORS.length] : '#CBD5E1'}
                  />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
};

