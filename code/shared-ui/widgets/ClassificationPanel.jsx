import React from 'react';
import WidgetBase from './WidgetBase';

/**
 * ClassificationPanel — colour-coded label badge for categorical outputs.
 *
 * @param {{ config: object|null, data: string | { label: string, confidence?: string } }} props
 * config.levels: [{ label, color, normalizedValue }]
 */
export default function ClassificationPanel({ config, data }) {
  const title = config?.title ?? 'Classification';
  const label = typeof data === 'string' ? data : (data?.label ?? '—');
  const confidence = typeof data === 'object' && data !== null ? data.confidence : null;
  const level = config?.levels?.find(l => l.label === label);
  const color = level?.color ?? 'var(--primary-color)';

  return (
    <WidgetBase title={title}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
        <span style={{
          display: 'inline-block',
          padding: '0.3rem 0.9rem',
          borderRadius: 20,
          fontSize: '0.85rem',
          fontWeight: 700,
          background: `${color}22`,
          color,
          border: `1.5px solid ${color}66`,
          letterSpacing: '0.02em',
        }}>
          {label}
        </span>
        {confidence && (
          <span style={{
            fontSize: '0.72rem',
            padding: '0.15rem 0.5rem',
            borderRadius: 10,
            background: 'var(--surface-2)',
            color: 'var(--text-muted-light)',
            fontStyle: 'italic',
          }}>
            {confidence}
          </span>
        )}
      </div>
    </WidgetBase>
  );
}
