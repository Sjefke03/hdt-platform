import React from 'react';

// Generic model-input layer, keyed by ontology data_type — the input-side mirror
// of the output vizRegistry/WidgetRenderer. Each entry provides a Control (how to
// edit the value) and a serialize() (how to turn it into the canonical JSON the
// model consumes). The shapes are the platform's single contract:
//   SCALAR       → { value }            (× attributes.scale, e.g. g → mg)
//   TIME_SERIES  → { timestamps_min, values }   (flat baseline from one number)
//   CATEGORICAL  → { value }
//   BOOLEAN      → { value }            (true/false toggle)
//   CONCEPT      → opaque object passthrough (parameter bundle)
// No model-specific term codes appear here; everything is driven by the term's
// data_type + attributes (declared in the ontology).
//
// Lives in shared-ui so both the user app (real inputs) and the management
// Dashboard Builder (preview) render identical controls.

function toNum(v, fallback = 0) {
  const n = parseFloat(v);
  return isNaN(n) ? fallback : n;
}

function toBool(v) {
  return v === true || v === 'true' || v === 1 || v === '1';
}

const inputStyle = {
  background: 'var(--surface-2)', border: '1px solid var(--border)',
  borderRadius: '7px', padding: '0.4rem 0.65rem', color: 'inherit', fontSize: '0.88rem',
};

function FieldLabel({ term }) {
  const unit = term.attributes?.unit;
  return (
    <span style={{ fontSize: '0.8rem', opacity: 0.7 }}>
      {term.name || term.code}{unit ? ` (${unit})` : ''}
    </span>
  );
}

// style: 'auto' (slider when a range exists) | 'slider' | 'input'
function ScalarControl({ term, value, onChange, style = 'auto' }) {
  const a = term.attributes || {};
  const hasRange = a.min != null && a.max != null;
  const showSlider = hasRange && style !== 'input';
  const showNumber = style !== 'slider' || !hasRange;
  const decimals = a.decimals;
  const current = value === '' || value == null ? (a.default ?? a.min ?? 0) : value;
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
      <span style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
        <FieldLabel term={term} />
        {showSlider && !showNumber && (
          <span style={{ fontSize: '0.78rem', fontVariantNumeric: 'tabular-nums', opacity: 0.85 }}>
            {decimals != null ? Number(current).toFixed(decimals) : current}
          </span>
        )}
      </span>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
        {showSlider && (
          <input type="range" min={a.min} max={a.max} step={a.step ?? 1}
            value={current}
            onChange={e => onChange(e.target.value)} style={{ flex: 1 }} />
        )}
        {showNumber && (
          <input type="number" min={a.min} max={a.max} step={a.step ?? 'any'}
            value={value ?? ''} onChange={e => onChange(e.target.value)}
            style={{ ...inputStyle, width: showSlider ? '80px' : '100%' }} />
        )}
      </div>
    </label>
  );
}

function TimeSeriesControl({ term, value, onChange }) {
  // A model input declared as a time series is entered here as a single fasting
  // baseline; serialize() expands it to a flat short series.
  const a = term.attributes || {};
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
      <FieldLabel term={term} />
      <input type="number" step={a.step ?? 0.1} min={a.min} max={a.max}
        value={value ?? ''} onChange={e => onChange(e.target.value)} style={inputStyle} />
    </label>
  );
}

function CategoricalControl({ term, value, onChange }) {
  const options = term.attributes?.options || [];
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
      <FieldLabel term={term} />
      <select value={value ?? ''} onChange={e => onChange(e.target.value)} style={inputStyle}>
        <option value="">— select —</option>
        {options.map(o => {
          const val = typeof o === 'object' ? o.value : o;
          const lbl = typeof o === 'object' ? (o.label ?? o.value) : o;
          return <option key={val} value={val}>{lbl}</option>;
        })}
      </select>
    </label>
  );
}

function BooleanControl({ term, value, onChange }) {
  const checked = toBool(value);
  return (
    <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.6rem', cursor: 'pointer' }}>
      <FieldLabel term={term} />
      <input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)}
        style={{ width: 16, height: 16, cursor: 'pointer' }} />
    </label>
  );
}

export const INPUT_REGISTRY = {
  SCALAR: {
    Control: ScalarControl,
    serialize: (v, term) => ({ value: toNum(v) * (term.attributes?.scale ?? 1) }),
  },
  TIME_SERIES: {
    Control: TimeSeriesControl,
    serialize: (v) => {
      // A meal-sequence object ({meals:[{clock_min,dose}], now_min}) passes through
      // verbatim — the cumulative predictor's input is an event list, not a sampled
      // curve. (Written by MealSequencePanel for the food what-if dashboard.)
      if (v && typeof v === 'object' && Array.isArray(v.meals)) return v;
      // A real curve (e.g. the OGTT editor) passes through verbatim; a lone
      // baseline number is expanded to a flat short series (legacy fallback).
      if (v && typeof v === 'object' && Array.isArray(v.values)) {
        return {
          timestamps_min: Array.isArray(v.timestamps_min) ? v.timestamps_min : v.values.map((_, i) => i),
          values: v.values.map(x => toNum(x)),
        };
      }
      const n = toNum(v);
      return { timestamps_min: [0, 1, 2], values: [n, n, n] };
    },
  },
  CATEGORICAL: {
    Control: CategoricalControl,
    serialize: (v) => ({ value: v }),
  },
  BOOLEAN: {
    Control: BooleanControl,
    serialize: (v) => ({ value: toBool(v) }),
  },
  // Parameter bundle: opaque passthrough, merged over fitted params by the caller.
  CONCEPT: {
    Control: null,
    serialize: (v) => ({ ...(v || {}) }),
  },
};

// Which data_types get a rendered field in a generic input form (the param
// bundle is handled by its own dedicated widget, so it is excluded here).
export const RENDERABLE_INPUT_TYPES = ['SCALAR', 'TIME_SERIES', 'CATEGORICAL', 'BOOLEAN'];

// Builds the `inputs` payload for POST /executable/run purely from the service's
// declared INPUT terms + the shared draft (+ fitted params for the bundle).
// Nothing model-specific: term.code is the key, term.data_type picks the shape.
export function buildInputs(terms, draft = {}, fittedParams = null) {
  const out = {};
  for (const t of terms) {
    if (t.io_type !== 'INPUT') continue;
    const reg = INPUT_REGISTRY[t.data_type];
    if (!reg) continue;

    if (t.data_type === 'CONCEPT') {
      const merged = { ...(fittedParams || {}), ...(draft[t.code] || {}) };
      if (Object.keys(merged).length) out[t.code] = reg.serialize(merged, t);
      continue;
    }

    const raw = draft[t.code] ?? t.attributes?.default;
    if (raw === undefined || raw === null || raw === '') continue; // optional / unprovided
    // A SCALAR analyte entered as a CURVE (grouped draws → {timestamps_min, values}, e.g. the
    // OGTT/CGM glucose+insulin editor) is handed over as a curve regardless of the term's SCALAR
    // data_type — mirroring the backend's _assemble_inputs contract (user_data_manager/logic.py:
    // a grouped panel member composed into a series). Otherwise the SCALAR serializer would collapse
    // the curve to {value: NaN→0} and the model loader would crash on the missing timestamps_min.
    if (raw && typeof raw === 'object' && Array.isArray(raw.values)) {
      out[t.code] = INPUT_REGISTRY.TIME_SERIES.serialize(raw);
      continue;
    }
    out[t.code] = reg.serialize(raw, t);
  }
  return out;
}
