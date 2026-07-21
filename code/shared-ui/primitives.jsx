// ============================================================================
// Shared UI primitives for both HDT frontends.
// Source of truth: code/shared-ui/primitives.jsx — synced into each app's
// src/design-system/ by scripts/sync-design.mjs. Do not edit the synced copy.
// ============================================================================
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X, ChevronRight, ChevronLeft, ChevronDown, Search, Check, RefreshCw } from 'lucide-react';

// Centered modal dialog. Renders through a portal to <body> so the fixed overlay
// is measured against the viewport, not a transform-based ancestor (the pages use
// a slide-in animation that would otherwise trap a fixed child). Esc and a
// backdrop click both close.
export function Modal({ open, onClose, title, subtitle, children, width = 560 }) {
  useEffect(() => {
    if (!open) return;
    const onKey = e => { if (e.key === 'Escape') onClose?.(); };
    window.addEventListener('keydown', onKey);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = prevOverflow;
    };
  }, [open, onClose]);

  if (!open) return null;

  return createPortal(
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal-dialog glass"
        style={{ maxWidth: width }}
        role="dialog"
        aria-modal="true"
        onClick={e => e.stopPropagation()}
      >
        <div className="modal-header">
          <div>
            {title && <h3 className="modal-title">{title}</h3>}
            {subtitle && <p className="section-card-subtitle text-muted">{subtitle}</p>}
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close">
            <X size={18} />
          </button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

export function PageHeader({ title, subtitle, actions }) {
  return (
    <div className="page-header">
      <div>
        <h2 className="page-title">{title}</h2>
        {subtitle && <p className="page-subtitle text-muted">{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

export function SectionCard({ title, subtitle, actions, children, className = '', bodyClassName = '', bodyStyle = {} }) {
  return (
    <section className={`glass glass-panel section-card ${className}`.trim()}>
      {(title || subtitle || actions) && (
        <div className="section-card-header">
          <div>
            {title && <h3 className="section-card-title">{title}</h3>}
            {subtitle && <p className="section-card-subtitle text-muted">{subtitle}</p>}
          </div>
          {actions && <div className="section-card-actions">{actions}</div>}
        </div>
      )}
      <div className={`section-card-body ${bodyClassName}`.trim()} style={bodyStyle}>
        {children}
      </div>
    </section>
  );
}

export function StateMessage({ state, message }) {
  if (!message) return null;
  return <p className={`state-message state-${state || 'info'}`}>{message}</p>;
}

// Glass button with a spinning refresh icon — the shared "reload this view" control.
// Used across both apps' page headers; the user app previously hand-rolled it inline.
export function ReloadButton({ onClick, loading = false, children = 'Reload', disabled = false }) {
  return (
    <button
      type="button"
      className="btn btn-glass"
      onClick={onClick}
      disabled={disabled || loading}
      style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}
    >
      <RefreshCw size={16} style={{ animation: loading ? 'spin 1s linear infinite' : 'none' }} />
      {loading ? 'Loading...' : children}
    </button>
  );
}

// Compact metric/stat card: an icon chip + label / value / sub. The overview-grid
// building block shared by the runtime dashboards (Executable Performance, System
// Performance). Drop into a `.grid-cards` container.
export function StatCard({ icon, label, value, sub }) {
  return (
    <div className="glass-panel glass flex-row hover-lift">
      {icon != null && (
        <div style={{ padding: '0.9rem', borderRadius: 12, background: 'rgba(255,255,255,0.05)' }}>{icon}</div>
      )}
      <div>
        <span className="text-muted" style={{ textTransform: 'uppercase', letterSpacing: '0.05em', fontSize: '0.78rem' }}>{label}</span>
        <h3 style={{ fontSize: '1.7rem', margin: '0.2rem 0' }}>{value}</h3>
        {sub != null && <span style={{ fontSize: '0.82rem', color: 'var(--primary-color)' }}>{sub}</span>}
      </div>
    </div>
  );
}

// Generic selectable browser list — consolidates the recurring "pick one of a list"
// pattern (run browser, ontology browsers) into one shared primitive. Each item:
// { id, title, subtitle?, right? }. The selected item is clearly marked (accent bar).
export function BrowserList({ items = [], selectedId, onSelect, ariaLabel, empty }) {
  if (!items.length) {
    return <p className="state-message state-info">{empty || 'Nothing to browse yet.'}</p>;
  }
  return (
    <div className="browser-list" role="listbox" aria-label={ariaLabel}>
      {items.map(it => {
        const active = it.id === selectedId;
        return (
          <button
            key={it.id}
            type="button"
            role="option"
            aria-selected={active}
            className={`browser-list-item ${active ? 'active' : ''}`}
            onClick={() => onSelect?.(it.id)}
          >
            <span className="browser-list-main">
              <span className="browser-list-title">{it.title}</span>
              {it.subtitle && <span className="browser-list-sub">{it.subtitle}</span>}
            </span>
            <span className="browser-list-right">{it.right ?? <ChevronRight size={16} />}</span>
          </button>
        );
      })}
    </div>
  );
}

// Searchable dropdown filter — a compact combobox for "pick one of N options".
// Generic over { value, label }; pass value="" (or null) for an "all / none" option.
// Closes on outside-click and Escape. Pattern derived from the management
// ServiceEditor TermPicker, generalised into a shared primitive.
export function FilterSelect({ options = [], value, onChange, placeholder = 'Search…', ariaLabel }) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDocClick = e => { if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false); };
    const onKey = e => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const selected = useMemo(
    () => options.find(o => String(o.value ?? '') === String(value ?? '')),
    [options, value],
  );

  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(o => (o.label || '').toLowerCase().includes(q));
  }, [options, query]);

  const commit = val => { onChange?.(val); setOpen(false); setQuery(''); };

  return (
    <div ref={wrapRef} className={`filter-select ${open ? 'open' : ''}`.trim()}>
      <button
        type="button"
        className="filter-select-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => setOpen(o => !o)}
      >
        <span className="filter-select-label">{selected ? selected.label : (options[0]?.label ?? placeholder)}</span>
        <ChevronDown size={15} className="filter-select-chevron" />
      </button>
      {open && (
        <div className="filter-select-menu" role="listbox" aria-label={ariaLabel}>
          <div className="filter-select-search">
            <Search size={13} style={{ opacity: 0.6, flexShrink: 0 }} />
            <input
              type="text"
              autoFocus
              value={query}
              placeholder={placeholder}
              onChange={e => setQuery(e.target.value)}
            />
          </div>
          <div className="filter-select-options">
            {results.length === 0 && <div className="filter-select-empty">No matches</div>}
            {results.map(o => {
              const active = String(o.value ?? '') === String(value ?? '');
              return (
                <button
                  key={String(o.value ?? '')}
                  type="button"
                  role="option"
                  aria-selected={active}
                  className={`filter-select-option ${active ? 'active' : ''}`.trim()}
                  onClick={() => commit(o.value)}
                >
                  <span className="filter-select-option-label">{o.label}</span>
                  {active && <Check size={14} className="filter-select-option-check" />}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

// Slice `items` to the current page, clamping the page into range.
export function paginate(items, page, size = 10) {
  const pageCount = Math.max(1, Math.ceil(items.length / size));
  const safe = Math.min(Math.max(1, page), pageCount);
  return { rows: items.slice((safe - 1) * size, safe * size), pageCount, page: safe };
}

// Prev / Next pager with an entry count. Renders nothing for a single page.
export function Pager({ page, pageCount, total, onPage }) {
  if (pageCount <= 1) return null;
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 10, marginTop: '0.85rem' }}>
      {total != null && <span className="text-muted" style={{ fontSize: '0.78rem', marginRight: 'auto' }}>{total} entries</span>}
      <button className="btn btn-glass" style={{ padding: '0.25rem 0.6rem' }} disabled={page <= 1} onClick={() => onPage(page - 1)}>
        <ChevronLeft size={14} /> Prev
      </button>
      <span className="text-muted" style={{ fontSize: '0.8rem' }}>Page {page} of {pageCount}</span>
      <button className="btn btn-glass" style={{ padding: '0.25rem 0.6rem' }} disabled={page >= pageCount} onClick={() => onPage(page + 1)}>
        Next <ChevronRight size={14} />
      </button>
    </div>
  );
}

export function JsonBlock({ value, className = '' }) {
  const [expanded, setExpanded] = useState(false);

  const content = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  const lines = content.split('\n');
  const isLarge = lines.length > 30;

  const displayContent = (!isLarge || expanded)
    ? content
    : lines.slice(0, 30).join('\n') + '\n\n... (truncated, ' + (lines.length - 30) + ' more lines)';

  return (
    <div style={{ position: 'relative' }}>
      <pre className={`json-block ${className}`.trim()} style={{ margin: 0 }}>
        {displayContent}
      </pre>
      {isLarge && (
        <button
          className="btn btn-glass"
          style={{ position: 'absolute', top: '0.5rem', right: '0.5rem', fontSize: '0.75rem', padding: '0.2rem 0.5rem' }}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? 'Show Less' : 'Show Full Output'}
        </button>
      )}
    </div>
  );
}
