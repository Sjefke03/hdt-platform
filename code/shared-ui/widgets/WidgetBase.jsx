import React from 'react';

// Shared widget shell. Owns the optional header (title + actions) and the body's
// overflow behaviour so content reliably fits the widget's box.
//
// fit:
//   'scroll'  (default) — body scrolls when its content overflows
//   'contain'           — body is a flex column with overflow hidden; the widget
//                         manages its own internal scroll / pinned footer
//                         (charts, forms, interactive panels)
//   'scale'             — body becomes a CSS container so a child can scale its
//                         font to fit (see .widget-scale-value in widgets.css)
export default function WidgetBase({
  children, title, actions, variant = 'card', fit = 'scroll', style,
}) {
  const base = { display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 };

  const header = (title != null || actions != null) ? (
    <div className="widget-header" style={{
      display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between',
      gap: '0.5rem', flexShrink: 0,
    }}>
      {title != null
        ? <div style={{ fontSize: '0.86rem', fontWeight: 700, color: 'var(--text-main-light)' }}>{title}</div>
        : <span />}
      {actions != null && <div style={{ flexShrink: 0 }}>{actions}</div>}
    </div>
  ) : null;

  const body = (
    <div
      className="widget-body"
      data-fit={fit}
      style={{
        flex: 1, minHeight: 0, minWidth: 0,
        display: 'flex', flexDirection: 'column', gap: '0.5rem',
        overflow: fit === 'scroll' ? 'auto' : 'hidden',
      }}
    >
      {children}
    </div>
  );

  const inner = <>{header}{body}</>;

  if (variant === 'card')
    return <div className="edes-chart-card" style={{ ...base, ...style }}>{inner}</div>;

  if (variant === 'glass')
    return <div className="glass" style={{ padding: '0.75rem 1.25rem', ...base, ...style }}>{inner}</div>;

  return <div style={{ ...base, ...style }}>{inner}</div>;
}
