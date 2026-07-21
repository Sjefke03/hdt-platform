import React from 'react';
import WidgetBase from './WidgetBase';

function resolveRowColor(metricConfig, value) {
  if (metricConfig?.thresholdDanger && value >= metricConfig.thresholdDanger) return 'var(--danger)';
  if (metricConfig?.thresholdWarn && value >= metricConfig.thresholdWarn) return 'var(--warn)';
  return 'var(--text-main-light)';
}

// Pull a scalar out of whatever shape the value arrives in (a bare number, a
// SCALAR wrapper {v}/{value}, or a stray object).
function toScalar(raw) {
  if (typeof raw === 'number') return raw;
  if (raw && typeof raw === 'object') {
    const v = raw.value ?? raw.v;
    return typeof v === 'number' ? v : null;
  }
  if (typeof raw === 'string' && raw.trim() !== '' && !isNaN(Number(raw))) return Number(raw);
  return null;
}

/**
 * MetricSetPanel — compact table of named key→value rows.
 * Inspects the bound `data` object dynamically: every numeric key becomes a row,
 * so a parameter bundle ({k1, k5, …}) renders whatever coefficients the scenario
 * actually fitted (e.g. ogtt4 adds k8, ogtt3 does not). config.metrics, when
 * present, only supplies display hints (label/unit/decimals/thresholds) per key —
 * it no longer gates which keys appear.
 *
 * @param {{ config: object|null, data: { [key: string]: any } }} props
 */
export default function MetricSetPanel({ config, data }) {
  const title = config?.title ?? 'Metrics';
  const hints = Object.fromEntries((config?.metrics ?? []).map(m => [m.key, m]));

  const rows = Object.entries(data || {})
    .map(([key, raw]) => ({ key, val: toScalar(raw), hint: hints[key] || {} }))
    .filter(r => r.val !== null);

  return (
    <WidgetBase title={title}>
      {rows.length === 0 ? (
        <span style={{ fontSize: '0.78rem', color: 'var(--text-muted-light)' }}>No data available</span>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))', gap: '0 1.25rem' }}>
          {rows.map(({ key, val, hint: m }) => {
            const decimals = m.decimals ?? 3;
            const color = resolveRowColor(m, val);
            const formatted = val.toFixed(decimals);
            return (
              <div
                key={key}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '0.5rem',
                  padding: '0.3rem 0',
                  borderBottom: '1px solid var(--border-faint)',
                }}
              >
                <span style={{ fontSize: '0.78rem', color: 'var(--text-muted-light)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {m.label ?? key}
                </span>
                <span style={{ fontSize: '0.82rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color, flexShrink: 0 }}>
                  {formatted}
                  {m.unit && (
                    <span style={{ fontWeight: 400, marginLeft: '0.25em', color: 'var(--text-muted-light)' }}>
                      {m.unit}
                    </span>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </WidgetBase>
  );
}
