import React from 'react';
import WidgetBase from './WidgetBase';
import { resolveDisplayColor } from './displayColor';

/**
 * ScalarPanel — compact stat card for a single numeric output value.
 * The value font scales to fit the widget's box (fit="scale") so it never clips.
 * Falls back gracefully if config is null.
 *
 * @param {{ config: object|null, value: number }} props
 */
export default function ScalarPanel({ config, value }) {
  const title = config?.title ?? 'Value';
  const unit = config?.unit ?? '';
  const description = config?.description ?? null;
  const decimals = config?.decimals ?? 2;
  const displayColor = resolveDisplayColor(config, value ?? 0);

  return (
    <WidgetBase title={title} fit="scale">
      <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
        <div style={{ display: 'flex', alignItems: 'baseline', gap: '0.4rem', flexWrap: 'wrap' }}>
          <span className="widget-scale-value" style={{
            fontWeight: 800, fontVariantNumeric: 'tabular-nums',
            color: displayColor, transition: 'color 0.2s', lineHeight: 1.05,
          }}>
            {(value ?? 0).toFixed(decimals)}
          </span>
          {unit && (
            <span style={{ fontSize: '0.85rem', color: 'var(--text-muted-light)' }}>{unit}</span>
          )}
        </div>
        {description && (
          <div style={{ fontSize: '0.72rem', color: 'var(--text-muted-light)', lineHeight: 1.4, marginTop: '0.3rem' }}>
            {description}
          </div>
        )}
      </div>
    </WidgetBase>
  );
}
