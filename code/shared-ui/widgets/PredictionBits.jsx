// Small presentational atoms shared by the VVUQ prediction panels.
import React from 'react';
import { C, MONO, num } from './predictionFormat.js';

// Relative fit-error bar — visual sense of how much better the winner is. `muted` =
// the method was computed but is unranked (insufficient coverage), so it is de-emphasised.
export function ErrorBar({ value, max, unit, best, muted }) {
  const pct = Math.max(4, Math.min(100, (value / max) * 100));
  const fill = muted ? 'var(--fg-faint)' : best ? 'var(--accent)' : 'var(--series-1)';
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', opacity: muted ? 0.6 : 1 }}>
      <div style={{ flex: 1, height: 8, borderRadius: 'var(--radius-pill)', background: 'var(--surface-3)', overflow: 'hidden', minWidth: 50 }}>
        <div style={{ width: `${pct}%`, height: '100%', borderRadius: 'var(--radius-pill)', background: fill, transition: 'width var(--dur) var(--ease-out)' }} />
      </div>
      <span style={{ fontFamily: MONO, fontSize: 13, color: muted ? 'var(--fg-muted)' : 'var(--fg)', minWidth: 52, textAlign: 'right' }}>
        {num(value, 3)}<span style={{ color: 'var(--fg-faint)', fontSize: 11, marginLeft: 3 }}>{unit}</span>
      </span>
    </div>
  );
}

export function CoveragePill({ ratio }) {
  const cls = ratio >= 0.7 ? 'status-ok' : ratio >= 0.5 ? 'status-warning' : 'status-danger';
  return <span className={`status-badge ${cls}`} style={{ fontFamily: MONO }}>{Math.round(ratio * 100)}%</span>;
}

export function PredictionLegend() {
  const items = [
    { c: C.measured, label: 'Measured (truth)' },
    { c: C.predicted, label: 'Predicted' },
  ];
  return (
    <div style={{ display: 'flex', gap: 'var(--space-4)', flexWrap: 'wrap' }}>
      {items.map(i => (
        <span key={i.label} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--fg-muted)' }}>
          <span style={{ width: 16, height: 0, borderTop: `3px solid ${i.c}` }} />{i.label}
        </span>
      ))}
    </div>
  );
}
