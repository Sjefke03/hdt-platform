import React from 'react';
import { Plus, LayoutGrid, Save, AlertTriangle, CheckCircle2, Zap, FileJson } from 'lucide-react';
import { bump, parseSemver } from './lib/semver';

export default function Toolbar({
  meta, isNew, addInput, addStep, addOutput, autoLayout, onAutoWire, onPreview,
  validation, bumpLevel, setBumpLevel, manualVersion, setManualVersion,
  onSave, saving,
}) {
  const base = meta.baseVersion;
  const semverOk = !!parseSemver(base);
  const nextVersion = isNew
    ? '1.0.0'
    : (bumpLevel === 'manual' || !semverOk) ? manualVersion : bump(base, bumpLevel);

  const errs = validation.errors.length;
  const warns = validation.warnings.length;

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
      <button className="btn btn-glass" onClick={addInput}><Plus size={14} /> Input</button>
      <button className="btn btn-glass" onClick={addStep}><Plus size={14} /> Step</button>
      <button className="btn btn-glass" onClick={addOutput}><Plus size={14} /> Output</button>
      <button className="btn btn-glass" onClick={autoLayout} title="Re-run layered layout"><LayoutGrid size={14} /> Layout</button>
      <button className="btn btn-glass" onClick={onAutoWire}
        title="Connect matching ontology terms across steps, create workflow inputs for unfed inputs, and expose unconsumed outputs">
        <Zap size={14} /> Auto-wire
      </button>
      <button className="btn btn-glass" onClick={onPreview} title="Preview the manifest that will be submitted">
        <FileJson size={14} /> Manifest
      </button>

      <span style={{ flex: 1 }} />

      <span style={{ fontSize: '0.74rem', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
        {errs > 0
          ? <><AlertTriangle size={14} color="var(--warn)" /> {errs} error{errs !== 1 ? 's' : ''}{warns > 0 ? `, ${warns} warning${warns !== 1 ? 's' : ''}` : ''}</>
          : warns > 0
            ? <><AlertTriangle size={14} color="var(--warn)" /> {warns} warning{warns !== 1 ? 's' : ''}</>
            : <><CheckCircle2 size={14} color="var(--ok)" /> valid</>}
      </span>

      {!isNew && (
        <span style={{ fontSize: '0.74rem' }} className="text-muted">
          v{base || '?'} →
        </span>
      )}
      {!isNew && semverOk && (
        <select value={bumpLevel} onChange={e => setBumpLevel(e.target.value)}
          style={{ fontSize: '0.78rem', padding: '0.2rem 0.3rem' }}>
          <option value="patch">patch</option>
          <option value="minor">minor</option>
          <option value="major">major</option>
          <option value="manual">manual…</option>
        </select>
      )}
      {!isNew && (bumpLevel === 'manual' || !semverOk) ? (
        <input type="text" value={manualVersion} onChange={e => setManualVersion(e.target.value)}
          placeholder="new version" style={{ width: 100, fontSize: '0.78rem', padding: '0.2rem 0.3rem', fontFamily: 'monospace' }} />
      ) : (
        <strong style={{ fontSize: '0.8rem', fontFamily: 'monospace' }}>{nextVersion || '?'}</strong>
      )}

      <button className="btn btn-primary" disabled={saving || errs > 0 || !nextVersion} onClick={() => onSave(nextVersion)}>
        <Save size={14} /> {saving ? 'Saving…' : isNew ? 'Register 1.0.0' : 'Save as new version'}
      </button>
    </div>
  );
}
