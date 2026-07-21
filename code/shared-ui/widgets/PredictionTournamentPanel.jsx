// Predictor-tournament standings table — which service predicts a measured observable
// best, ranked, with fit error (RMSE), MAE and margin. Pure & presentational: it
// renders standings passed in (per-user OR a single cohort patient's). The caller wraps
// it in a SectionCard and handles the empty state.
import React from 'react';
import { ChevronRight } from 'lucide-react';
import { MONO, num, serviceName } from './predictionFormat.js';
import { ErrorBar, CoveragePill } from './PredictionBits.jsx';

export default function PredictionTournamentPanel({
  standings = [], selectedMethod, onSelectMethod, unit = '', labelFor = serviceName,
}) {
  if (!standings.length) return null;
  const ranked = standings.filter(s => s.rank != null);
  const maxRmse = Math.max(...ranked.map(s => s.accumulated_error ?? s.metrics?.rmse ?? 0), 1e-9);
  const selectable = typeof onSelectMethod === 'function';
  return (
    <div className="table-container">
      <table>
        <thead>
          <tr>
            <th style={{ width: 36 }} aria-label="select" />
            <th style={{ width: 52 }}>Rank</th>
            <th>Service</th>
            <th style={{ width: '26%' }}>Fit error (RMSE)</th>
            <th style={{ textAlign: 'right' }}>MAE</th>
            <th style={{ textAlign: 'right' }}>± margin</th>
            <th style={{ textAlign: 'right' }}>Coverage</th>
          </tr>
        </thead>
        <tbody>
          {standings.map(s => {
            const m = s.metrics || {};
            const rmse = s.accumulated_error ?? m.rmse ?? 0;
            const active = s.method === selectedMethod;
            const isWinner = s.rank === 1;
            return (
              <tr key={s.method} onClick={selectable ? () => onSelectMethod(s.method) : undefined}
                title={selectable ? 'Click to inspect' : undefined}
                aria-selected={active}
                style={{
                  cursor: selectable ? 'pointer' : 'default',
                  background: active ? 'var(--accent-bg)' : undefined,
                  boxShadow: active ? 'inset 3px 0 0 var(--accent)' : undefined,
                }}>
                <td style={{ width: 36, color: active ? 'var(--accent)' : 'var(--fg-faint)' }}>
                  <ChevronRight size={16} style={{ verticalAlign: '-3px' }} />
                </td>
                <td style={{ fontFamily: MONO, fontWeight: 700, color: isWinner ? 'var(--accent)' : undefined }}>
                  {s.rank == null ? '—' : s.rank}
                </td>
                <td style={{ fontWeight: active ? 700 : 500, color: active ? 'var(--accent)' : undefined }}>
                  {labelFor(s.method)}
                </td>
                <td>
                  <ErrorBar value={rmse} max={maxRmse} unit={unit} best={isWinner} muted={s.rank == null} />
                </td>
                <td style={{ textAlign: 'right', fontFamily: MONO }}>{num(m.mae, 2)}</td>
                <td style={{ textAlign: 'right', fontFamily: MONO }}>±{num(s.margin_of_error, 2)}</td>
                <td style={{ textAlign: 'right' }}>{m.coverage_ratio == null ? '—' : <CoveragePill ratio={m.coverage_ratio} />}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="text-muted" style={{ fontSize: 12, margin: '0.4rem 0 0' }}>
        Ranked by RMSE between each service's predicted curve and the measured readings —
        interpolated onto every measurement, in absolute {unit || 'units'} (lower is better),
        pooled across all predicted days. <strong>MAE</strong> is the mean absolute error and
        <strong> ± margin</strong> the 95% residual half-width — both in the same units.
        <strong> Coverage</strong> shows how much of the measured window a service actually
        predicted; a low (amber/red) value means its rank rests on less data.
      </p>
    </div>
  );
}
