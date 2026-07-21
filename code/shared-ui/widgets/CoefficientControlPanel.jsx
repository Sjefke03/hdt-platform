import React from 'react';
import { RotateCcw, Play, Loader } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { INPUT_REGISTRY } from './inputRegistry';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

// Interactive control panel: renders one control per ontology INPUT term so a user
// can tune model inputs and re-run. Generalised from the original coefficient-only
// slider panel — the control type is chosen by the term's data_type:
//   SCALAR      → slider (when a range exists) and/or number input
//   CATEGORICAL → dropdown
//   BOOLEAN     → toggle
//   CONCEPT     → grouped coefficient sliders (the parameter bundle)
//
//   • bound   → one control per bound INPUT term (bind any ontology value)
//   • unbound → the model's CONCEPT parameter bundle (legacy behaviour, so
//               existing EDES dashboards render exactly as before)
//
// Edits are ephemeral (shared draft, keyed by term code) and never overwrite the
// fitted calibration; "Reset" clears them. display_config:
//   controlStyle: 'auto' | 'slider' | 'input'         (default 'auto')
//   showRun:      boolean                              (default true)
//   submitLabel:  string
//   params:       [{key,label,min,max,step,decimals}]  (fallback bundle fields)

// Grouped sliders for a CONCEPT parameter bundle. Effective value resolves
// ephemeral override → fitted calibration → midpoint default.
export function ConceptFields({ term, config, ctx }) {
  const { draft, setDraftField, fittedParams } = ctx;
  const code = term?.code ?? config.paramsTermCode ?? 'HDT-EDES-PARAMS';
  const fields = term?.attributes?.fields ?? config.params ?? [];
  const overrides = draft[code] || {};
  const asInput = config.controlStyle === 'input';

  function effective(f) {
    if (overrides[f.key] != null) return overrides[f.key];
    if (fittedParams && fittedParams[f.key] != null) return fittedParams[f.key];
    return (f.min + f.max) / 2;
  }
  function setOverride(key, value) {
    setDraftField(code, { ...overrides, [key]: parseFloat(value) });
  }

  if (!fields.length) {
    return <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>No tunable coefficients declared for this model.</span>;
  }

  return fields.map(f => {
    const val = effective(f);
    const decimals = f.decimals ?? 3;
    const overridden = overrides[f.key] != null;
    return (
      <label key={f.key} style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
        <span style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.76rem', opacity: 0.75 }}>
          <span>{f.label ?? f.key}</span>
          <span style={{ fontVariantNumeric: 'tabular-nums', color: overridden ? 'var(--primary-color)' : 'inherit', fontWeight: overridden ? 700 : 400 }}>
            {Number(val).toFixed(decimals)}
          </span>
        </span>
        {asInput ? (
          <input type="number" min={f.min} max={f.max} step={f.step ?? 0.001}
            value={val} onChange={e => setOverride(f.key, e.target.value)}
            style={{ background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 7, padding: '0.35rem 0.6rem', color: 'inherit', fontSize: '0.85rem' }} />
        ) : (
          <input type="range" min={f.min} max={f.max} step={f.step ?? 0.001}
            value={val} onChange={e => setOverride(f.key, e.target.value)} className="edes-slider" />
        )}
      </label>
    );
  });
}

export default function CoefficientControlPanel({ config = {}, title, bindings = [] }) {
  const ctx = useDashboardInteraction();
  const { serviceTerms, draft, setDraftField, running, runScenario } = ctx;

  // Which terms this control edits: the bound INPUT terms, or — when unbound — the
  // model's CONCEPT parameter bundle (legacy), falling back to config.params.
  const boundCodes = (bindings || []).map(b => b.term_code).filter(Boolean);
  let terms;
  if (boundCodes.length) {
    terms = boundCodes
      .map(code => serviceTerms.find(t => t.code === code))
      .filter(t => t && t.io_type === 'INPUT');
  } else {
    const bundle = serviceTerms.find(t => t.io_type === 'INPUT' && t.data_type === 'CONCEPT');
    terms = bundle
      ? [bundle]
      : [{ code: config.paramsTermCode ?? 'HDT-EDES-PARAMS', data_type: 'CONCEPT', attributes: { fields: config.params ?? [] } }];
  }

  const controlStyle = config.controlStyle ?? 'auto';
  const showRun = config.showRun !== false;
  const submitLabel = config.submitLabel ?? 'Run with these coefficients';

  const codes = terms.map(t => t.code);
  const hasOverrides = codes.some(c => {
    const v = draft[c];
    if (v == null) return false;
    if (typeof v === 'object') return Object.keys(v).length > 0;
    return v !== '';
  });
  function resetAll() { codes.forEach(c => setDraftField(c, undefined)); }

  const resetButton = (
    <button type="button" onClick={resetAll} disabled={!hasOverrides} className="btn btn-glass"
      style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', fontSize: '0.72rem', padding: '0.25rem 0.55rem', borderRadius: 6, opacity: hasOverrides ? 1 : 0.45, cursor: hasOverrides ? 'pointer' : 'default' }}>
      <RotateCcw size={12} /> Reset
    </button>
  );

  return (
    <WidgetBase title={title ?? 'Model Coefficients'} actions={resetButton} fit="contain">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.7rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
        {terms.length === 0 ? (
          <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>No input terms bound to this control.</span>
        ) : terms.map(t => {
          if (t.data_type === 'CONCEPT') {
            return <ConceptFields key={t.code} term={t} config={config} ctx={ctx} />;
          }
          const Control = INPUT_REGISTRY[t.data_type]?.Control;
          if (!Control) return null;
          return (
            <Control key={t.code} term={t} style={controlStyle}
              value={draft[t.code] ?? ''} onChange={v => setDraftField(t.code, v)} />
          );
        })}
      </div>

      {showRun && (
        <button type="button" onClick={runScenario} disabled={running} className="btn"
          style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '0.5rem', background: 'var(--primary-color)', color: '#fff', padding: '0.5rem 1rem', borderRadius: '8px', border: 'none', cursor: running ? 'not-allowed' : 'pointer', opacity: running ? 0.6 : 1, marginTop: '0.6rem', flexShrink: 0 }}>
          {running
            ? <><Loader size={14} style={{ animation: 'spin 1s linear infinite' }} /> Running…</>
            : <><Play size={14} /> {submitLabel}</>}
        </button>
      )}
    </WidgetBase>
  );
}
