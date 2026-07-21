import React, { useState, useMemo } from 'react';
import { PageHeader, SectionCard } from '../ui/UserUI';
import Modal from '../Modal';
import OntologyPanel from './OntologyPanel';
import BodySystemGrid from './BodySystemGrid';
import JsonPreviewPanel from './JsonPreviewPanel';

// ── Static catalogs ──────────────────────────────────────────────────────────

const TERM_CATALOG = [
  { termCode: 'HDT-EDES-PLASMA-GLUCOSE',       displayName: 'Plasma Glucose',          displayType: 'timeseries', unit: 'mmol/L', color: '#22c55e', normalizeMax: 12,   thresholdWarn: 7.8, thresholdDanger: 11.1 },
  { termCode: 'HDT-EDES-PLASMA-INSULIN',       displayName: 'Plasma Insulin',           displayType: 'timeseries', unit: 'mU/L',   color: '#818cf8', normalizeMax: 100 },
  { termCode: 'HDT-EDES-GUT-GLUCOSE',          displayName: 'Gut Glucose Absorption',   displayType: 'timeseries', unit: 'mg',     color: '#f97316', normalizeMax: 3000 },
  { termCode: 'HDT-EDES-INTERSTITIUM-INSULIN', displayName: 'Interstitial Insulin',     displayType: 'timeseries', unit: 'mU/L',   color: '#2dd4bf', normalizeMax: 12 },
  { termCode: 'HDT-EDES-FIT-PARAMS',           displayName: 'Model Fit Parameters',     displayType: 'metric_set', unit: '' },
  { termCode: '14749-6',                       displayName: 'Plasma Glucose (LOINC)',   displayType: 'timeseries', unit: 'mmol/L', color: '#22c55e' },
  { termCode: '20448-7',                       displayName: 'Insulin (LOINC)',          displayType: 'timeseries', unit: 'mU/L',   color: '#818cf8' },
];

const BODY_SYSTEMS = [
  { svgKey: 'digestive',   label: 'Digestive',   organs: ['Small Intestine', 'Liver & Gallbladder'] },
  { svgKey: 'circulatory', label: 'Circulatory', organs: ['Heart'] },
  { svgKey: 'endocrine',   label: 'Endocrine',   organs: ['Pancreas', 'Kidneys'] },
  { svgKey: 'muscle',      label: 'Muscle',      organs: [] },
];

// ── Shared form styles ────────────────────────────────────────────────────────

const INPUT_STYLE = {
  width: '100%',
  padding: '0.5rem 0.75rem',
  background: 'var(--surface-2)',
  border: '1px solid var(--border)',
  borderRadius: '8px',
  color: '#fff',
  fontSize: '0.9rem',
  boxSizing: 'border-box',
};

const LABEL_STYLE = {
  display: 'block',
  marginBottom: '0.3rem',
  fontSize: '0.8rem',
  color: 'var(--surface-2)',
};

const FIELD = { marginBottom: '1rem' };

// ── OutputConfigForm ──────────────────────────────────────────────────────────

function OutputConfigForm({ termCode, existing, onSave, onClose }) {
  const defaults = TERM_CATALOG.find(t => t.termCode === termCode) || {};

  const [form, setForm] = useState({
    displayName:    existing?.title          ?? defaults.displayName   ?? termCode,
    displayType:    existing?.displayType    ?? defaults.displayType   ?? 'timeseries',
    unit:           existing?.unit           ?? defaults.unit          ?? '',
    color:          existing?.color          ?? defaults.color         ?? '#818cf8',
    priority:       existing?.priority       ?? 1,
    normalizeMax:   existing?.normalizeMax   ?? defaults.normalizeMax  ?? '',
    thresholdWarn:  existing?.thresholdWarn  ?? defaults.thresholdWarn ?? '',
    thresholdDanger:existing?.thresholdDanger ?? defaults.thresholdDanger ?? '',
  });

  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const showThresholds = form.displayType === 'timeseries' || form.displayType === 'scalar';
  const showNormalize  = form.displayType === 'timeseries' || form.displayType === 'scalar';

  function handleSave() {
    const config = {
      title:       form.displayName,
      displayType: form.displayType,
      unit:        form.unit,
      color:       form.color,
      priority:    Number(form.priority) || 1,
    };
    if (showNormalize  && form.normalizeMax    !== '') config.normalizeMax    = Number(form.normalizeMax);
    if (showThresholds && form.thresholdWarn   !== '') config.thresholdWarn   = Number(form.thresholdWarn);
    if (showThresholds && form.thresholdDanger !== '') config.thresholdDanger = Number(form.thresholdDanger);
    onSave(termCode, config);
    onClose();
  }

  return (
    <div style={{ width: '100%' }}>
      <p style={{ color: 'rgba(255,255,255,0.45)', fontSize: '0.78rem', marginTop: 0, marginBottom: '1.25rem', fontFamily: 'monospace' }}>
        {termCode}
      </p>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Display Name</label>
        <input style={INPUT_STYLE} value={form.displayName} onChange={e => set('displayName', e.target.value)} />
      </div>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Display Type</label>
        <select style={INPUT_STYLE} value={form.displayType} onChange={e => set('displayType', e.target.value)}>
          <option value="timeseries">timeseries</option>
          <option value="scalar">scalar</option>
          <option value="metric_set">metric_set</option>
          <option value="classification">classification</option>
        </select>
      </div>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Unit</label>
        <input style={INPUT_STYLE} value={form.unit} onChange={e => set('unit', e.target.value)} />
      </div>

      <div style={{ ...FIELD, display: 'flex', gap: '0.75rem' }}>
        <div style={{ flex: 1 }}>
          <label style={LABEL_STYLE}>Color</label>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <input
              type="color"
              value={form.color}
              onChange={e => set('color', e.target.value)}
              style={{ width: '44px', height: '34px', border: 'none', background: 'none', cursor: 'pointer', padding: 0 }}
            />
            <span style={{ color: 'rgba(255,255,255,0.65)', fontSize: '0.82rem', fontFamily: 'monospace' }}>{form.color}</span>
          </div>
        </div>
        <div style={{ flex: 1 }}>
          <label style={LABEL_STYLE}>Priority</label>
          <input
            type="number" min={1} max={99}
            style={INPUT_STYLE}
            value={form.priority}
            onChange={e => set('priority', e.target.value)}
          />
        </div>
      </div>

      {showNormalize && (
        <div style={FIELD}>
          <label style={LABEL_STYLE}>Normalize Max</label>
          <input type="number" style={INPUT_STYLE} value={form.normalizeMax} onChange={e => set('normalizeMax', e.target.value)} />
        </div>
      )}

      {showThresholds && (
        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <div style={{ ...FIELD, flex: 1 }}>
            <label style={LABEL_STYLE}>Warn Threshold</label>
            <input type="number" style={INPUT_STYLE} value={form.thresholdWarn} onChange={e => set('thresholdWarn', e.target.value)} />
          </div>
          <div style={{ ...FIELD, flex: 1 }}>
            <label style={LABEL_STYLE}>Danger Threshold</label>
            <input type="number" style={INPUT_STYLE} value={form.thresholdDanger} onChange={e => set('thresholdDanger', e.target.value)} />
          </div>
        </div>
      )}

      {(form.displayType === 'metric_set' || form.displayType === 'classification') && (
        <p style={{ color: 'var(--surface-2)', fontSize: '0.8rem', fontStyle: 'italic', marginBottom: '1rem' }}>
          No thresholds or normalize max for {form.displayType} outputs.
        </p>
      )}

      <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'flex-end', marginTop: '0.5rem' }}>
        <button className="btn btn-glass" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" onClick={handleSave}>Save</button>
      </div>
    </div>
  );
}

// ── OrganCouplingForm ─────────────────────────────────────────────────────────

function OrganCouplingForm({ termCode, svgKey, organGroupId, existing, displayType, onSave, onClose }) {
  const [form, setForm] = useState({
    organGroupId: existing?.organGroupId ?? organGroupId ?? '',
    labelX:       existing?.labelPos?.x  ?? 80,
    labelY:       existing?.labelPos?.y  ?? 50,
    labelSide:    existing?.labelSide    ?? 'left',
    description:  existing?.description  ?? '',
    valueKey:     existing?.valueKey     ?? '',
    normalizeMax: existing?.normalizeMax ?? '',
  });

  const set = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const showValueKey   = displayType === 'metric_set';
  const showNormalize  = displayType === 'metric_set' || displayType === 'scalar';

  function handleSave() {
    const config = {
      svgKey,
      organGroupId: form.organGroupId,
      labelPos:     { x: Number(form.labelX), y: Number(form.labelY) },
      labelSide:    form.labelSide,
      description:  form.description,
      valueKey:     showValueKey && form.valueKey ? form.valueKey : null,
      normalizeMax: showNormalize && form.normalizeMax !== '' ? Number(form.normalizeMax) : null,
    };
    onSave(termCode, config);
    onClose();
  }

  return (
    <div style={{ width: '100%' }}>
      <p style={{ color: 'rgba(255,255,255,0.45)', fontSize: '0.78rem', marginTop: 0, marginBottom: '1.25rem', fontFamily: 'monospace' }}>
        {termCode} → {svgKey}
      </p>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Organ Group ID</label>
        <input style={INPUT_STYLE} value={form.organGroupId} onChange={e => set('organGroupId', e.target.value)} />
      </div>

      <div style={{ display: 'flex', gap: '0.75rem' }}>
        <div style={{ ...FIELD, flex: 1 }}>
          <label style={LABEL_STYLE}>Label X</label>
          <input type="number" style={INPUT_STYLE} value={form.labelX} onChange={e => set('labelX', e.target.value)} />
        </div>
        <div style={{ ...FIELD, flex: 1 }}>
          <label style={LABEL_STYLE}>Label Y</label>
          <input type="number" style={INPUT_STYLE} value={form.labelY} onChange={e => set('labelY', e.target.value)} />
        </div>
      </div>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Label Side</label>
        <select style={INPUT_STYLE} value={form.labelSide} onChange={e => set('labelSide', e.target.value)}>
          <option value="left">left</option>
          <option value="right">right</option>
        </select>
      </div>

      <div style={FIELD}>
        <label style={LABEL_STYLE}>Description</label>
        <input style={INPUT_STYLE} value={form.description} onChange={e => set('description', e.target.value)} />
      </div>

      {showValueKey && (
        <div style={FIELD}>
          <label style={LABEL_STYLE}>Value Key (for metric_set)</label>
          <input
            style={INPUT_STYLE}
            value={form.valueKey}
            onChange={e => set('valueKey', e.target.value)}
            placeholder="e.g. k1"
          />
        </div>
      )}

      {showNormalize && (
        <div style={FIELD}>
          <label style={LABEL_STYLE}>Normalize Max</label>
          <input type="number" style={INPUT_STYLE} value={form.normalizeMax} onChange={e => set('normalizeMax', e.target.value)} />
        </div>
      )}

      <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'flex-end', marginTop: '0.5rem' }}>
        <button className="btn btn-glass" onClick={onClose}>Cancel</button>
        <button className="btn btn-primary" onClick={handleSave}>Save</button>
      </div>
    </div>
  );
}

// ── ManifestBuilder (page) ────────────────────────────────────────────────────

export default function ManifestBuilder() {
  const [outputs, setOutputs]               = useState(new Map());
  const [organMarkers, setOrganMarkers]     = useState([]);
  const [selectedTermCode, setSelectedTermCode] = useState(null);
  const [activeModal, setActiveModal]       = useState(null);

  // Live JSON — recomputed only when outputs or organMarkers change
  const liveJson = useMemo(() => {
    const outputArr = [...outputs.entries()].map(([termCode, cfg]) => {
      const entry = {
        termCode,
        displayName: cfg.title,
        displayType: cfg.displayType,
        unit:        cfg.unit,
        color:       cfg.color,
        priority:    cfg.priority,
      };
      if (cfg.normalizeMax    !== undefined) entry.normalizeMax    = cfg.normalizeMax;
      if (cfg.thresholdWarn   !== undefined) entry.thresholdWarn   = cfg.thresholdWarn;
      if (cfg.thresholdDanger !== undefined) entry.thresholdDanger = cfg.thresholdDanger;
      return entry;
    });
    return { version: '1', outputs: outputArr, organMarkers };
  }, [outputs, organMarkers]);

  // Coupled-organ lookup: "termCode|svgKey|organGroupId" → true
  const coupledSet = useMemo(
    () => new Set(organMarkers.map(m => `${m.termCode}|${m.svgKey}|${m.organGroupId}`)),
    [organMarkers]
  );

  function handleSaveOutput(termCode, config) {
    setOutputs(prev => new Map(prev).set(termCode, config));
  }

  function handleSaveOrganMarker(termCode, config) {
    setOrganMarkers(prev => {
      const idx = prev.findIndex(
        m => m.termCode === termCode && m.svgKey === config.svgKey && m.organGroupId === config.organGroupId
      );
      const marker = { ...config, termCode };
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = marker;
        return next;
      }
      return [...prev, marker];
    });
  }

  function handleRemoveOutput(termCode) {
    setOutputs(prev => { const m = new Map(prev); m.delete(termCode); return m; });
    setOrganMarkers(prev => prev.filter(m => m.termCode !== termCode));
    if (selectedTermCode === termCode) setSelectedTermCode(null);
  }

  function handleClearAll() {
    setOutputs(new Map());
    setOrganMarkers([]);
    setSelectedTermCode(null);
  }

  function handleCoupleOrgan(svgKey, organGroupId) {
    if (!selectedTermCode) return;
    const existing = organMarkers.find(
      m => m.termCode === selectedTermCode && m.svgKey === svgKey && m.organGroupId === organGroupId
    );
    setActiveModal({ type: 'organ', termCode: selectedTermCode, svgKey, organGroupId, existing });
  }

  return (
    <div>
      <PageHeader
        title="Manifest Builder"
        actions={
          <button className="btn btn-glass" style={{ fontSize: '0.85rem' }} onClick={handleClearAll}>
            Clear All
          </button>
        }
      />

      <div style={{ display: 'flex', gap: '1.5rem', alignItems: 'flex-start' }}>

        {/* ── Left: Ontology ── */}
        <div style={{ width: '280px', flexShrink: 0 }}>
          <OntologyPanel
            catalog={TERM_CATALOG}
            selectedTermCode={selectedTermCode}
            onSelectTermCode={setSelectedTermCode}
            onAddAsOutput={termCode => {
              const existing = outputs.get(termCode);
              setActiveModal({ type: 'output', termCode, existing });
            }}
          />
        </div>

        {/* ── Center: Body Systems + Output Grid ── */}
        <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: '1.5rem' }}>
          <SectionCard
            title="Body Systems"
            subtitle={selectedTermCode ? `Coupling: ${selectedTermCode}` : 'Select a term code first'}
          >
            <BodySystemGrid
              systems={BODY_SYSTEMS}
              selectedTermCode={selectedTermCode}
              coupledSet={coupledSet}
              onCoupleOrgan={handleCoupleOrgan}
            />
          </SectionCard>

          <SectionCard
            title="Configured Outputs"
            subtitle={`${outputs.size} output${outputs.size !== 1 ? 's' : ''}`}
          >
            {outputs.size === 0 ? (
              <p style={{ color: 'var(--text-muted-light)', fontStyle: 'italic', fontSize: '0.9rem', margin: 0 }}>
                No outputs configured yet. Select a term code and click "Add as Output Panel".
              </p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
                {[...outputs.entries()].map(([termCode, cfg]) => {
                  const myMarkers = organMarkers.filter(m => m.termCode === termCode);
                  return (
                    <div
                      key={termCode}
                      style={{
                        background: 'var(--surface-2)',
                        border: '1px solid var(--border)',
                        borderRadius: '10px',
                        padding: '0.85rem 1rem',
                        display: 'flex',
                        alignItems: 'center',
                        gap: '0.75rem',
                      }}
                    >
                      <div style={{
                        width: '14px', height: '14px', borderRadius: '50%',
                        background: cfg.color || '#818cf8', flexShrink: 0,
                      }} />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontWeight: 600, fontSize: '0.9rem', color: 'var(--text-main-light)' }}>
                          {cfg.title}
                        </div>
                        <div style={{
                          fontSize: '0.78rem', color: 'var(--text-muted-light)',
                          display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginTop: '0.2rem',
                        }}>
                          <span style={{ background: 'var(--surface-2)', borderRadius: '4px', padding: '0 6px' }}>
                            {cfg.displayType}
                          </span>
                          {cfg.unit && <span>{cfg.unit}</span>}
                          {myMarkers.length > 0 && (
                            <span>
                              {myMarkers.length} organ{myMarkers.length !== 1 ? 's' : ''}: {myMarkers.map(m => m.organGroupId).join(', ')}
                            </span>
                          )}
                          <span style={{ opacity: 0.5, fontFamily: 'monospace' }}>{termCode}</span>
                        </div>
                      </div>
                      <button
                        className="btn btn-glass"
                        style={{ fontSize: '0.75rem', padding: '0.25rem 0.6rem' }}
                        onClick={() => setActiveModal({ type: 'output', termCode, existing: cfg })}
                      >
                        Edit
                      </button>
                      <button
                        className="btn btn-glass"
                        style={{ fontSize: '0.75rem', padding: '0.25rem 0.6rem', color: '#f87171' }}
                        onClick={() => handleRemoveOutput(termCode)}
                      >
                        Remove
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </SectionCard>
        </div>

        {/* ── Right: JSON Preview ── */}
        <div style={{ width: '320px', flexShrink: 0 }}>
          <JsonPreviewPanel json={liveJson} />
        </div>
      </div>

      {/* OutputConfigForm modal */}
      <Modal
        isOpen={activeModal?.type === 'output'}
        onClose={() => setActiveModal(null)}
        title="Configure Output Panel"
        size="sm"
      >
        {activeModal?.type === 'output' && (
          <OutputConfigForm
            termCode={activeModal.termCode}
            existing={activeModal.existing}
            onSave={handleSaveOutput}
            onClose={() => setActiveModal(null)}
          />
        )}
      </Modal>

      {/* OrganCouplingForm modal */}
      <Modal
        isOpen={activeModal?.type === 'organ'}
        onClose={() => setActiveModal(null)}
        title="Couple Organ Marker"
        size="sm"
      >
        {activeModal?.type === 'organ' && (
          <OrganCouplingForm
            termCode={activeModal.termCode}
            svgKey={activeModal.svgKey}
            organGroupId={activeModal.organGroupId}
            existing={activeModal.existing}
            displayType={outputs.get(activeModal.termCode)?.displayType ?? 'timeseries'}
            onSave={handleSaveOrganMarker}
            onClose={() => setActiveModal(null)}
          />
        )}
      </Modal>
    </div>
  );
}
