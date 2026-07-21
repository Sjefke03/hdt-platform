import React, { useEffect, useLayoutEffect, useMemo, useState, useCallback, useRef } from 'react';
import { createPortal } from 'react-dom';
import GridLayout from 'react-grid-layout';
import 'react-grid-layout/css/styles.css';
import 'react-resizable/css/styles.css';
import { Plus, Trash2, X, ArrowLeft, Upload } from 'lucide-react';
import { PageHeader, StateMessage, BrowserList } from './ui/AdminUI';
import UploadModal from './UploadModal';
import { dashboardUploadConfig } from './uploadConfigs';
import {
  getWidgetMeta, SAMPLE_SERVICE_TERMS, SAMPLE_RUNS,
  WidgetInteractionProvider, DEFAULT_INTERACTION, BodyMapLayer,
} from '@ds/widgets';

const API_BASE = import.meta.env.VITE_API_URL || '';

const SVG_ORGAN_GROUPS = {
  digestive:   ['Stomach', 'Liver & Gallbladder', 'Small Intestine', 'Large Intestine', 'Apendix'],
  circulatory: ['Heart', 'Veins', 'Arteries'],
  endocrine:   ['Pancreas', 'Kidneys', 'Thyroid', 'M Reproductive System'],
  muscle:      ['muscle-front'],
};

// Anatomy SVGs are served from this app's /public/SVGs (copied from the user app)
// so the Body Map preview renders the real widget, not a placeholder.
const SVG_URLS = {
  digestive:   '/SVGs/system-digestive.svg',
  circulatory: '/SVGs/system-circulatory.svg',
  muscle:      '/SVGs/muscle-front-colored.svg',
  endocrine:   '/SVGs/system-endocrine-male.svg',
};

// Single full-width canvas — 12-column grid (the former Desktop preview).
const GRID_COLS = 12;

// Glass surface shared by the three builder columns (matches SectionCard's look).
const PANEL_CLASS = 'glass';
const panelStyle = (extra = {}) => ({
  borderRadius: 'var(--radius-lg)',
  padding: 'var(--space-5)',
  overflowY: 'auto',
  display: 'flex',
  flexDirection: 'column',
  gap: 'var(--space-3)',
  ...extra,
});

async function api(path, opts) {
  const r = await fetch(`${API_BASE}/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  // Tolerate empty bodies (e.g. 204) and surface HTTP errors instead of letting a
  // blind r.json() reject — a silent rejection here used to lock the Save button.
  const text = await r.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text || null; }
  if (!r.ok) {
    const detail = data && typeof data === 'object' ? (data.detail ?? data.error) : data;
    throw new Error(typeof detail === 'string' ? detail : `${r.status} ${r.statusText}`);
  }
  return data;
}

// ── Widget preview ──────────────────────────────────────────────────────────────
// Registry-driven: every widget renders its REAL shared component so the builder
// preview matches the live user dashboard. Display widgets get sample data;
// interactive controls render inside a mock interaction provider (sample terms +
// runs, inert actions); the Body Map fetches its SVG.
function PlaceholderPreview({ icon, text }) {
  return (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '0.3rem', color: '#888' }}>
      <span style={{ fontSize: '1.4rem' }}>{icon}</span>
      <span style={{ fontSize: '0.62rem', fontWeight: 600, textAlign: 'center' }}>{text}</span>
    </div>
  );
}

function BodyMapPreview({ displayConfig }) {
  const [svg, setSvg] = useState('');
  const svgKey = displayConfig?.svgKey || 'digestive';
  useEffect(() => {
    const url = SVG_URLS[svgKey];
    if (!url) { setSvg(''); return; }
    let live = true;
    fetch(url).then(r => (r.ok ? r.text() : '')).then(t => { if (live) setSvg(t); }).catch(() => {});
    return () => { live = false; };
  }, [svgKey]);

  const source = displayConfig?.organMarkers?.length
    ? displayConfig.organMarkers
    : getWidgetMeta('BodyMapLayer').sample.config.organMarkers;
  const markers = source.map(om => ({
    organMarker: { organGroupId: om.organGroupId, labelPos: om.labelPos, labelSide: om.labelSide, termCode: om.termCode },
    measureConfig: { color: om.color, unit: om.unit, title: om.label ?? om.termCode, thresholdWarn: om.thresholdWarn, thresholdDanger: om.thresholdDanger },
    value: (om.normalizeMax ?? 1) * 0.6,
    normalizedValue: 0.6,
  }));

  if (!svg) return <PlaceholderPreview icon="🫀" text="Body map" />;
  return <BodyMapLayer svgKey={svgKey} svgContent={svg} markers={markers} />;
}

function WidgetPreview({ widget, mockInteraction }) {
  const key = widget.component_key;
  const meta = getWidgetMeta(key);
  const displayConfig = widget.display_config || {};

  if (meta.preview === 'bodymap') return <BodyMapPreview displayConfig={displayConfig} />;
  if (!meta.component || meta.preview === 'static') {
    return <PlaceholderPreview icon={meta.icon ?? '📦'} text={meta.previewText ?? meta.label ?? key} />;
  }

  const Comp = meta.component;

  // Interactive controls read the interaction context — render them inside the mock.
  if (meta.preview === 'control' || meta.needsInteraction) {
    return (
      <WidgetInteractionProvider value={mockInteraction}>
        <Comp
          config={displayConfig}
          title={widget.title ?? displayConfig.title ?? meta.label}
          bindings={widget.bindings ?? []}
        />
      </WidgetInteractionProvider>
    );
  }

  // Display widget: sample config under the live display_config so edits show.
  const cfg = { ...(meta.sample?.config || {}), ...displayConfig };
  const sampleProps = meta.sample?.props || {};
  return <Comp config={cfg} {...sampleProps} />;
}

// ── Palette card (draggable) ───────────────────────────────────────────────────
function PaletteCard({ component, onDragStart }) {
  const key = component.component_key;
  const meta = getWidgetMeta(key);
  const label = meta.label || key.replace('Panel', '').replace('Layer', '').replace('Strip', '');
  return (
    <div
      draggable
      className="hover-lift"
      onDragStart={e => {
        e.dataTransfer.setData('componentKey', key);
        onDragStart(key);
      }}
      title={`Drag to add ${label}`}
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        gap: '0.25rem',
        padding: '0.5rem 0.75rem',
        borderRadius: 'var(--radius-md)',
        border: '1px solid var(--border-strong)',
        background: 'var(--surface)',
        cursor: 'grab',
        userSelect: 'none',
        minWidth: 72,
        fontSize: '0.7rem',
        color: 'var(--fg)',
        flexShrink: 0,
      }}
    >
      <span style={{ fontSize: '1.2rem' }}>{meta.icon ?? '📦'}</span>
      <span className="text-muted" style={{ textAlign: 'center', lineHeight: 1.2, fontSize: '0.7rem' }}>
        {label}
      </span>
    </div>
  );
}

// ── Organ Marker Editor ────────────────────────────────────────────────────────
function OrganMarkerEditor({ markers = [], svgKey, availableTerms, onChange }) {
  const groups = SVG_ORGAN_GROUPS[svgKey] ?? [];

  function update(idx, key, value) {
    onChange(markers.map((m, i) => i === idx ? { ...m, [key]: value } : m));
  }

  function updateLabelPos(idx, axis, value) {
    onChange(markers.map((m, i) =>
      i === idx ? { ...m, labelPos: { ...(m.labelPos ?? {}), [axis]: parseFloat(value) || 0 } } : m
    ));
  }

  function addMarker() {
    onChange([...markers, { termCode: '', organGroupId: groups[0] ?? '', labelPos: { x: 50, y: 50 }, labelSide: 'right', normalizeMax: 1, color: 'var(--accent)', unit: '', label: '' }]);
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
      {markers.map((m, idx) => (
        <div key={idx} style={{ border: '1px solid var(--border)', borderRadius: 'var(--radius-md)', padding: '0.75rem', position: 'relative' }}>
          <button
            className="btn btn-danger"
            onClick={() => onChange(markers.filter((_, i) => i !== idx))}
            style={{ position: 'absolute', top: 6, right: 6, padding: '0.2rem 0.4rem' }}
            title="Remove marker"
          >
            <X size={13} />
          </button>
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '0.4rem' }}>
            <label className="field-label">Term Code</label>
            <label className="field-label">Organ Group</label>
            <select value={m.termCode} onChange={e => update(idx, 'termCode', e.target.value)} style={{ minWidth: 0, width: '100%' }}>
              <option value="">— select term —</option>
              {availableTerms.map(t => (
                <option key={t.id} value={t.code}>{t.code} ({t.system})</option>
              ))}
            </select>
            <select value={m.organGroupId} onChange={e => update(idx, 'organGroupId', e.target.value)} style={{ minWidth: 0, width: '100%' }}>
              {groups.map(g => <option key={g} value={g}>{g}</option>)}
            </select>
            <label className="field-label">Label X (%)</label>
            <label className="field-label">Label Y (%)</label>
            <input type="number" value={m.labelPos?.x ?? 50} onChange={e => updateLabelPos(idx, 'x', e.target.value)} />
            <input type="number" value={m.labelPos?.y ?? 50} onChange={e => updateLabelPos(idx, 'y', e.target.value)} />
            <label className="field-label">Label Side</label>
            <label className="field-label">Normalize Max</label>
            <select value={m.labelSide ?? 'right'} onChange={e => update(idx, 'labelSide', e.target.value)} style={{ minWidth: 0, width: '100%' }}>
              <option value="left">left</option>
              <option value="right">right</option>
            </select>
            <input type="number" value={m.normalizeMax ?? 1} onChange={e => update(idx, 'normalizeMax', parseFloat(e.target.value) || 1)} />
            <label className="field-label">Color</label>
            <label className="field-label">Unit</label>
            <input type="color" value={m.color ?? '#22c55e'} onChange={e => update(idx, 'color', e.target.value)} style={{ padding: 2, height: '2.2rem', width: '100%' }} />
            <input type="text" value={m.unit ?? ''} onChange={e => update(idx, 'unit', e.target.value)} placeholder="mmol/L" />
            <label className="field-label" style={{ gridColumn: '1/-1' }}>Display Label</label>
            <input type="text" value={m.label ?? ''} onChange={e => update(idx, 'label', e.target.value)} placeholder="e.g. Plasma Glucose" style={{ gridColumn: '1/-1' }} />
          </div>
        </div>
      ))}
      <button className="btn btn-glass" onClick={addMarker} style={{ alignSelf: 'flex-start' }}>
        <Plus size={14} /> Add Organ Marker
      </button>
    </div>
  );
}

// ── Widget Property Editor ─────────────────────────────────────────────────────
function WidgetEditor({ widget, availableTerms, onSave, onDelete }) {
  const [title, setTitle]         = useState(widget.title ?? '');
  const [display, setDisplay]     = useState(widget.display_config ?? {});
  const [saving, setSaving]       = useState(false);
  const [newTerm, setNewTerm]     = useState('');

  const fields = getWidgetMeta(widget.component_key).configFields ?? [];

  // Group available terms by io_type if the data has that field
  const outputTerms = availableTerms.filter(t => !t.io_type || t.io_type === 'OUTPUT');
  const inputTerms  = availableTerms.filter(t => t.io_type === 'INPUT');
  const isControl   = getWidgetMeta(widget.component_key).category === 'control';
  // Controls bind to INPUT terms; display widgets bind to OUTPUT terms.
  const termOptions = isControl
    ? (inputTerms.length > 0 ? inputTerms : availableTerms)
    : (outputTerms.length > 0 ? outputTerms : availableTerms);

  function setDisplayField(key, value) {
    setDisplay(prev => ({ ...prev, [key]: value }));
  }

  function parseJsonField(key, raw) {
    try { setDisplayField(key, JSON.parse(raw)); } catch { /* keep as string until valid */ }
  }

  async function handleSave() {
    setSaving(true);
    try {
      // layout_config is managed by drag-and-drop; only save title + display_config
      await onSave({ title, display_config: display });
    } finally {
      // Always release the button, even if the save request threw — otherwise it
      // stays stuck on "Saving…" and no further save is possible.
      setSaving(false);
    }
  }

  async function handleAddBinding() {
    if (!newTerm) return;
    // Determine the system from the selected term if possible
    const termObj = availableTerms.find(t => t.code === newTerm);
    const system  = termObj?.system ?? '';
    try {
      await api(`/widget/${widget.id}/binding`, {
        method: 'POST',
        body: JSON.stringify({ term_code: newTerm, term_system: system }),
      });
      setNewTerm('');
      onSave(null); // trigger refresh
    } catch (e) {
      // Surface through the parent's toast by re-throwing into a no-op is not possible
      // here (no setter); log so the failure isn't silent and leave the form intact.
      console.error('Add binding failed:', e);
    }
  }

  return (
    <div className="form-stack">
      <div className="text-muted" style={{ fontSize: '0.75rem', fontFamily: 'var(--font-mono)', overflowWrap: 'anywhere' }}>{widget.component_key}</div>

      <div>
        <label className="field-label">Title</label>
        <input value={title} onChange={e => setTitle(e.target.value)} style={{ width: '100%' }} />
      </div>

      {fields.length > 0 && <div className="field-label" style={{ marginBottom: 0 }}>Display Config</div>}
      {fields.map(f => (
        <div key={f.key}>
          <label className="field-label">{f.label}</label>
          {f.type === 'organ_editor' ? (
            <OrganMarkerEditor
              markers={display.organMarkers ?? []}
              svgKey={display.svgKey ?? ''}
              availableTerms={availableTerms}
              onChange={v => setDisplayField('organMarkers', v)}
            />
          ) : f.type === 'select' ? (
            <select value={display[f.key] ?? ''} onChange={e => setDisplayField(f.key, e.target.value)} style={{ width: '100%' }}>
              {f.options.map(o => <option key={o} value={o}>{o === '' ? '— none —' : o}</option>)}
            </select>
          ) : f.type === 'checkbox' ? (
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.82rem' }}>
              <input type="checkbox" checked={display[f.key] !== false} onChange={e => setDisplayField(f.key, e.target.checked)} />
              <span className="text-muted">enabled</span>
            </label>
          ) : f.type === 'color' ? (
            <input type="color" value={display[f.key] ?? '#22c55e'} onChange={e => setDisplayField(f.key, e.target.value)} style={{ padding: 2, height: '2.2rem', width: '100%' }} />
          ) : f.type === 'json' ? (
            <textarea
              rows={3}
              className="json-textarea"
              style={{ minHeight: 0 }}
              defaultValue={JSON.stringify(display[f.key] ?? (f.key.endsWith('s') ? [] : {}), null, 2)}
              onBlur={e => parseJsonField(f.key, e.target.value)}
            />
          ) : f.type === 'number' ? (
            <input type="number" step="any" value={display[f.key] ?? ''} onChange={e => setDisplayField(f.key, e.target.value === '' ? undefined : parseFloat(e.target.value))} style={{ width: '100%' }} />
          ) : (
            <input type="text" value={display[f.key] ?? ''} onChange={e => setDisplayField(f.key, e.target.value)} style={{ width: '100%' }} />
          )}
        </div>
      ))}

      <div>
        <label className="field-label">Data Bindings{isControl ? ' (service inputs)' : ''}</label>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
          {(widget.bindings ?? []).map(b => (
            <div key={b.id} style={{
              fontSize: '0.8rem', padding: '0.3rem 0.5rem', borderRadius: 'var(--radius-sm)',
              background: 'var(--accent-bg)', border: '1px solid var(--accent-line)', color: 'var(--fg)',
              minWidth: 0, overflowWrap: 'anywhere',
            }}>
              <strong>{b.term_name ?? b.term_code}</strong>{' '}
              <span className="text-muted" style={{ fontFamily: 'var(--font-mono)', fontSize: '0.72rem' }}>{b.term_code}</span>
              {b.unit ? <span className="text-muted"> · {b.unit}</span> : null}
            </div>
          ))}
        </div>
      </div>

      <div style={{ display: 'flex', gap: '0.4rem', minWidth: 0 }}>
        <select value={newTerm} onChange={e => setNewTerm(e.target.value)} style={{ flex: 2, minWidth: 0 }}>
          <option value="">{isControl ? '— bind an input term —' : '— bind an output term —'}</option>
          {termOptions.map(t => (
            <option key={t.id} value={t.code}>{t.name ? `${t.name} — ${t.code}` : t.code}{t.system ? ` (${t.system})` : ''}</option>
          ))}
        </select>
        <button className="btn btn-glass" onClick={handleAddBinding} style={{ padding: '0.4rem 0.6rem' }} title="Add binding">
          <Plus size={15} />
        </button>
      </div>
      {(isControl ? inputTerms.length === 0 : outputTerms.length === 0) && availableTerms.length > 0 && (
        <div className="text-muted" style={{ fontSize: '0.72rem' }}>
          No {isControl ? 'input' : 'output'} terms declared on this service — showing all terms.
        </div>
      )}

      <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.25rem' }}>
        <button className="btn btn-primary" onClick={handleSave} disabled={saving} style={{ flex: 1 }}>
          {saving ? 'Saving…' : 'Save Widget'}
        </button>
        <button className="btn btn-danger" onClick={onDelete}>
          <Trash2 size={15} /> Delete
        </button>
      </div>
    </div>
  );
}

// ── Main DashboardBuilder ──────────────────────────────────────────────────────
export default function DashboardBuilder() {
  const [services, setServices]               = useState([]);
  const [selectedService, setSelectedService] = useState(null);
  const [dashboards, setDashboards]           = useState([]);
  const [selectedDashboard, setSelectedDashboard] = useState(null);
  const [selectedWidget, setSelectedWidget]   = useState(null);
  const [visualComponents, setVisualComponents] = useState([]);
  const [availableTerms, setAvailableTerms]   = useState([]);
  const [newDashName, setNewDashName]         = useState('');
  const [uploadOpen, setUploadOpen]           = useState(false);
  const [status, setStatus]                   = useState(null); // { message, state }
  const [draggingKey, setDraggingKey]         = useState(null);
  const [canvasWidth, setCanvasWidth]         = useState(800);
  const gridSurfaceRef                        = useRef(null);

  // canvasWidth is the measured inner width of the grid surface div (the element
  // GridLayout actually sits in), so it already excludes the scroll padding and the
  // frame border — feed it straight through.
  const gridWidth = canvasWidth;

  // A dashboard being selected switches us from the selector landing to the editor.
  const inEditor = !!selectedDashboard;

  // Transient toast helper. Success/info confirmations auto-clear (see effect below);
  // errors are set with state 'error' and linger so a failed save stays visible.
  const notify = useCallback((message, state = 'success') => setStatus({ message, state }), []);

  // Mock interaction value so interactive control widgets render a real (inert)
  // preview. Uses the service's real terms when they carry data_type, else samples.
  const mockInteraction = useMemo(() => {
    const terms = availableTerms.some(t => t.data_type) ? availableTerms : SAMPLE_SERVICE_TERMS;
    return {
      ...DEFAULT_INTERACTION,
      serviceTerms: terms,
      runs: SAMPLE_RUNS,
      selectedRunId: SAMPLE_RUNS[0]?.run_id ?? null,
    };
  }, [availableTerms]);

  useEffect(() => {
    api('/services').then(d => setServices(d.services ?? [])).catch(() => {});
    api('/visual-components').then(d => setVisualComponents(d.components ?? [])).catch(() => {});
  }, []);

  // Read the grid surface width synchronously so GridLayout never renders at the
  // wrong size. The surface div has no border/padding, so its border-box width is
  // exactly the space available to GridLayout. Re-runs when the editor mounts.
  useLayoutEffect(() => {
    if (gridSurfaceRef.current) {
      setCanvasWidth(Math.floor(gridSurfaceRef.current.getBoundingClientRect().width));
    }
  }, [inEditor]);

  // Keep width in sync as the surface resizes (re-attaches when the editor mounts).
  useEffect(() => {
    const el = gridSurfaceRef.current;
    if (!el) return;
    const ro = new ResizeObserver(entries => {
      const w = Math.floor(entries[0].contentRect.width);
      if (w > 0) setCanvasWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [inEditor]);

  // Success/info messages are transient confirmations ("Widget saved.", etc.) — auto-clear
  // them so a stale banner never lingers as a stubborn header above the editor. Errors
  // stay put until the next action so a failed save can't be missed.
  useEffect(() => {
    if (!status || status.state === 'error' || status.state === 'danger') return undefined;
    const t = setTimeout(() => setStatus(null), 2500);
    return () => clearTimeout(t);
  }, [status]);

  const loadDashboards = useCallback((serviceId) => {
    api(`/service/${serviceId}/dashboards`)
      .then(d => {
        setDashboards(d.dashboards ?? []);
        setSelectedDashboard(null);
        setSelectedWidget(null);
      })
      .catch(() => {});
  }, []);

  function selectService(svc) {
    setSelectedService(svc);
    loadDashboards(svc.id);
    api(`/service/${svc.id}/terms`)
      .then(d => setAvailableTerms(d.terms ?? []))
      .catch(() => setAvailableTerms([]));
  }

  function selectDashboard(d) {
    api(`/service/${selectedService.id}/dashboards`)
      .then(data => {
        const fresh = (data.dashboards ?? []).find(x => x.id === d.id) ?? d;
        setDashboards(data.dashboards ?? []);
        setSelectedDashboard(fresh);
        setSelectedWidget(null);
      })
      .catch(e => notify(`Could not load dashboard: ${e.message}`, 'error'));
  }

  async function createDashboard() {
    if (!newDashName || !selectedService) return;
    try {
      const result = await api('/dashboard', {
        method: 'POST',
        body: JSON.stringify({ service_id: selectedService.id, name: newDashName }),
      });
      setNewDashName('');
      loadDashboards(selectedService.id);
      notify(`Dashboard "${result?.dashboard?.name ?? newDashName}" created.`);
    } catch (e) {
      notify(`Create failed: ${e.message}`, 'error');
    }
  }

  async function addWidget(componentKey, position = null) {
    if (!componentKey || !selectedDashboard) return;
    const size = getWidgetMeta(componentKey).defaultLayout ?? { w: 4, h: 3 };
    const layoutConfig = position
      ? { x: position.x, y: position.y, w: size.w, h: size.h }
      : { x: 0, y: 0, w: size.w, h: size.h };
    try {
      await api(`/dashboard/${selectedDashboard.id}/widget`, {
        method: 'POST',
        body: JSON.stringify({ component_key: componentKey, title: componentKey, layout_config: layoutConfig }),
      });
      selectDashboard(selectedDashboard);
      notify('Widget added.');
    } catch (e) {
      notify(`Add failed: ${e.message}`, 'error');
    }
  }

  async function saveWidget(widgetId, changes) {
    if (!changes) {
      // Called after adding a binding — need a full refresh to get new binding data
      selectDashboard(selectedDashboard);
      return;
    }
    try {
      // layout_config is excluded from changes (managed by drag-and-drop)
      await api(`/widget/${widgetId}`, {
        method: 'PUT',
        body: JSON.stringify(changes),
      });
      // Update local state without resetting selectedWidget or scrambling positions
      const updated = { ...selectedWidget, ...changes };
      setSelectedWidget(updated);
      setSelectedDashboard(prev => ({
        ...prev,
        widgets: (prev.widgets ?? []).map(w => w.id === widgetId ? { ...w, ...changes } : w),
      }));
      notify('Widget saved.');
    } catch (e) {
      notify(`Save failed: ${e.message}`, 'error');
    }
  }

  async function deleteWidget(widgetId) {
    try {
      await api(`/widget/${widgetId}`, { method: 'DELETE' });
      setSelectedWidget(null);
      selectDashboard(selectedDashboard);
      notify('Widget deleted.');
    } catch (e) {
      notify(`Delete failed: ${e.message}`, 'error');
    }
  }

  // Return from the editor to the service/dashboard selector landing.
  function exitEditor() {
    setSelectedDashboard(null);
    setSelectedWidget(null);
  }

  function handleDrop(layout, item) {
    const key = draggingKey;
    setDraggingKey(null);
    if (!key) return;
    addWidget(key, { x: item.x, y: item.y });
  }

  // ── Selector landing: pick a service, then a dashboard ──────────────────────
  // Mirrors the Services pane → Service editor flow: choose up front, then the
  // full-width editor takes over. Keeps the canvas from fighting a sidebar for
  // horizontal space (so the full-width canvas fits).
  if (!inEditor) {
    return (
      <div className="animate-slide-in page-stack">
        <PageHeader
          title="Dashboard Builder"
          subtitle="Pick a service and dashboard to open the editor."
          actions={(
            <button className="btn btn-primary" onClick={() => setUploadOpen(true)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Upload size={16} /> Upload Dashboard
            </button>
          )}
        />

        <UploadModal
          open={uploadOpen}
          onClose={() => setUploadOpen(false)}
          config={dashboardUploadConfig}
          onSuccess={() => { if (selectedService) loadDashboards(selectedService.id); }}
        />

        {status && <StateMessage state={status.state} message={status.message} />}

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 'var(--space-4)', alignItems: 'start' }}>
          {/* Step 1 — service */}
          <div className={PANEL_CLASS} style={panelStyle({ overflowY: 'visible' })}>
            <h3 className="section-card-title">1 · Select a service</h3>
            <BrowserList
              ariaLabel="Select a service"
              items={services.map(s => ({ id: s.id, title: s.name }))}
              selectedId={selectedService?.id ?? null}
              onSelect={id => { const svc = services.find(s => s.id === id); if (svc) selectService(svc); }}
              empty="No services found."
            />
          </div>

          {/* Step 2 — dashboard */}
          <div className={PANEL_CLASS} style={panelStyle({ overflowY: 'visible' })}>
            <h3 className="section-card-title">2 · Select a dashboard</h3>
            {!selectedService ? (
              <StateMessage state="info" message="Select a service first." />
            ) : (
              <>
                <BrowserList
                  ariaLabel="Select a dashboard"
                  items={dashboards.map(d => {
                    const n = d.widgets?.length ?? 0;
                    return { id: d.id, title: d.name, subtitle: `${n} widget${n !== 1 ? 's' : ''}` };
                  })}
                  selectedId={selectedDashboard?.id ?? null}
                  onSelect={id => { const d = dashboards.find(x => x.id === id); if (d) selectDashboard(d); }}
                  empty="No dashboards yet — create one below."
                />
                <div className="flex-row" style={{ gap: '0.4rem', marginTop: 'var(--space-2)' }}>
                  <input
                    value={newDashName}
                    onChange={e => setNewDashName(e.target.value)}
                    placeholder="New dashboard…"
                    style={{ flex: 1, minWidth: 0 }}
                    onKeyDown={e => e.key === 'Enter' && createDashboard()}
                  />
                  <button className="btn btn-primary" onClick={createDashboard} style={{ padding: '0.45rem 0.6rem', flexShrink: 0 }} title="Create dashboard">
                    <Plus size={15} /> Create
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    );
  }

  // ── Editor: full-width canvas + property panel ──────────────────────────────
  return (
    <div className="animate-slide-in" style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)', height: '100%' }}>
      <PageHeader
        title="Dashboard Builder"
        subtitle={`${selectedService?.name ?? ''} · ${selectedDashboard.name}`}
        actions={(
          <button className="btn btn-glass" onClick={exitEditor}>
            <ArrowLeft size={14} /> Back to dashboards
          </button>
        )}
      />

      {status && <StateMessage state={status.state} message={status.message} />}

      {/* Canvas on the left, a permanent widget-editor box reserved on the right. */}
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 400px', gap: 'var(--space-4)', flex: 1, minHeight: 0 }}>

        {/* ── Center: widget palette + canvas ── */}
        <div className={PANEL_CLASS} style={panelStyle({ padding: 0, gap: 'var(--space-3)' })}>
          {(
            <>
              {/* Widget palette strip */}
              <div style={{ padding: 'var(--space-4) var(--space-4) 0' }}>
                <div className="text-muted" style={{ fontSize: '0.78rem', marginBottom: '0.4rem' }}>
                  Drag a widget onto the canvas, or click to add at origin
                </div>
                <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                  {visualComponents.map(c => (
                    <div key={c.id} onClick={() => addWidget(c.component_key)}>
                      <PaletteCard component={c} onDragStart={setDraggingKey} />
                    </div>
                  ))}
                </div>
              </div>

              {/* Canvas scroll container */}
              <div style={{ overflowY: 'auto', flex: 1, display: 'flex', flexDirection: 'column', padding: '0 var(--space-4) var(--space-4)' }}>
                {/* Full-width canvas frame */}
                <div style={{ display: 'flex' }}>
                  {/* Outer browser-style frame */}
                  <div
                    style={{
                      width: '100%',
                      border: '3px solid var(--border-strong)',
                      borderRadius: 10,
                      boxShadow: 'var(--shadow-md)',
                      background: 'var(--surface-2)',
                      overflow: 'hidden',
                      flexShrink: 0,
                    }}
                  >
                  {/* Browser title bar */}
                  <div style={{
                    background: 'var(--surface)',
                    borderBottom: '1px solid var(--border)',
                    padding: '0.3rem 0.75rem',
                    display: 'flex',
                    alignItems: 'center',
                    gap: '0.4rem',
                  }}>
                    <span style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--danger)', display: 'inline-block' }} />
                    <span style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--warn)', display: 'inline-block' }} />
                    <span style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--ok)', display: 'inline-block' }} />
                    <span className="text-muted" style={{ flex: 1, fontSize: '0.65rem', textAlign: 'center' }}>
                      {selectedDashboard.name}
                    </span>
                  </div>

                  {/* Grid canvas — light surface simulating the live user dashboard screen */}
                  <div ref={gridSurfaceRef} style={{ background: '#f4f4f5', minHeight: 300 }}>
                    <GridLayout
                      className="layout"
                      cols={GRID_COLS}
                      rowHeight={60}
                      width={gridWidth}
                      compactType={null}
                      preventCollision={false}
                      isDroppable={true}
                      droppingItem={{ i: '__drop__', h: 3, w: 4 }}
                      onDrop={handleDrop}
                      layout={(selectedDashboard.widgets ?? []).map(w => {
                        const lc = w.layout_config ?? {};
                        const min = getWidgetMeta(w.component_key).minLayout ?? { w: 2, h: 2 };
                        return { i: w.id, x: lc.x ?? 0, y: lc.y ?? 0, w: lc.w ?? 4, h: lc.h ?? 2, minW: min.w, minH: min.h };
                      })}
                      onLayoutChange={newLayout => {
                        newLayout.forEach(item => {
                          if (item.i === '__drop__') return;
                          const w = (selectedDashboard.widgets ?? []).find(x => x.id === item.i);
                          const lc = w?.layout_config ?? {};
                          if (lc.x !== item.x || lc.y !== item.y || lc.w !== item.w || lc.h !== item.h) {
                            api(`/widget/${item.i}`, {
                              method: 'PUT',
                              body: JSON.stringify({ layout_config: { x: item.x, y: item.y, w: item.w, h: item.h } }),
                            }).catch(() => {});
                          }
                        });
                      }}
                      style={{ minHeight: 300 }}
                    >
                      {(selectedDashboard.widgets ?? []).map(w => {
                        const isSelected = selectedWidget?.id === w.id;
                        return (
                          <div
                            key={w.id}
                            onClick={() => setSelectedWidget(w)}
                            style={{
                              border: `2px solid ${isSelected ? 'var(--accent)' : 'var(--accent-line)'}`,
                              borderRadius: 8,
                              padding: '0.4rem 0.5rem',
                              cursor: 'pointer',
                              background: '#ffffff',
                              color: '#111',
                              transition: 'border-color 0.12s',
                              display: 'flex',
                              flexDirection: 'column',
                              height: '100%',
                              boxSizing: 'border-box',
                              overflow: 'hidden',
                            }}
                          >
                            {/* Widget header */}
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '0.2rem', flexShrink: 0 }}>
                              <div>
                                <div style={{ fontSize: '0.72rem', fontWeight: 700, color: '#111' }}>{w.title}</div>
                                <div style={{ fontSize: '0.62rem', color: '#888' }}>{w.component_key}</div>
                              </div>
                              {w.bindings?.length > 0 && (
                                <div style={{ fontSize: '0.6rem', color: '#aaa', textAlign: 'right', maxWidth: '50%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                  {w.bindings.map(b => b.term_code).join(', ')}
                                </div>
                              )}
                            </div>
                            {/* Visual preview — pointer events disabled so drag/resize still works */}
                            <div style={{ pointerEvents: 'none', flex: 1, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
                              <WidgetPreview widget={w} mockInteraction={mockInteraction} />
                            </div>
                          </div>
                        );
                      })}
                    </GridLayout>
                  </div>
                  </div>
                </div>
              </div>
            </>
          )}
        </div>

        {/* ── Right: reserved 340px column. The editor itself is rendered as a
            body-portaled fixed card (below) docked exactly onto this space, so it
            follows the scroll. This empty anchor keeps the space reserved so the
            canvas never grows under the panel — it reads as a docked column, not a
            pop-up. (Plain position:sticky can't work here: an overflow:auto ancestor
            — .main-content — that never scrolls scopes and defeats it.) ── */}
        <div aria-hidden="true" />

      </div>

      {/* Docked, scroll-following widget editor. Fixed to the viewport so it stays in
          view as the page scrolls and fills the screen height; right/width match the
          reserved column (right gutter = --space-8, width 400). top:104 clears the
          page header + "Back" button; bottom:--space-8 stretches it to fill the
          viewport height. Portaled to <body> to escape the ancestor's retained
          `animate-slide-in` transform, which would otherwise capture position:fixed. */}
      {createPortal(
        <div
          className={`${PANEL_CLASS} animate-slide-in`}
          style={panelStyle({
            position: 'fixed',
            top: 104,
            bottom: 'var(--space-8)',
            right: 'var(--space-8)',
            width: 400,
            boxShadow: 'var(--shadow-lg)',
            zIndex: 20,
            // Keep the docked editor readable: never scroll sideways — compress
            // its contents to the 400px column and scroll only vertically.
            overflowX: 'hidden',
          })}
        >
          <h3 className="section-card-title">Properties</h3>
          {!selectedWidget
            ? <StateMessage state="info" message="Click a widget to edit it." />
            : (
              <WidgetEditor
                key={selectedWidget.id}
                widget={selectedWidget}
                availableTerms={availableTerms}
                onSave={changes => saveWidget(selectedWidget.id, changes)}
                onDelete={() => deleteWidget(selectedWidget.id)}
              />
            )
          }
        </div>,
        document.body,
      )}
    </div>
  );
}
