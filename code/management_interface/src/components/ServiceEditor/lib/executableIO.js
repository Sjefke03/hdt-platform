// Shared helpers for turning a registered executable's `definitions` (from
// GET /executable/list) into editor IO. Handle ids ARE ontology term codes, so both
// the property panel (auto-fill) and auto-wire key off `ioMeta[code]`.

export const uniq = arr => [...new Set(arr)];

// Map an ontology data_type to the CWL-ish `type` string used in workflow
// input/output defs (matches the hand-authored EDES manifests: scalars are
// `float`, everything structured is `object`). `?` marks an optional input.
export function cwlTypeFor(dataType, { optional = false } = {}) {
  const base = {
    SCALAR: 'float',
    BOOLEAN: 'boolean',
    CATEGORICAL: 'string',
    TIME_SERIES: 'object',
    BUNDLE: 'object',
    CONCEPT: 'object',
  }[(dataType || '').toUpperCase()] || 'object';
  return optional ? `${base}?` : base;
}

// inKeys / outNames (term codes) + per-handle metadata for one executable.
export function deriveExecutableIO(executable) {
  const defs = executable?.definitions || [];
  const inKeys = [];
  const outNames = [];
  const ioMeta = {};
  for (const d of defs) {
    const code = d.ontology_term_code;
    if (!code) continue;
    const io = d.type === 'INPUT' ? 'INPUT' : 'OUTPUT';
    (io === 'INPUT' ? inKeys : outNames).push(code);
    ioMeta[code] = {
      io,
      defType: d.type,                 // INPUT | OUTPUT
      dataType: d.data_type || '',
      required: d.required !== false,
      unit: d.unit || '',
      name: d.name || '',
    };
  }
  return { inKeys: uniq(inKeys), outNames: uniq(outNames), ioMeta };
}
