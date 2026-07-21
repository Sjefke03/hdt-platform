import React, { useEffect, useState } from 'react';
import { SectionCard, StateMessage } from './ui/AdminUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Relations browser — sits below the systems browser and mirrors its layout: an
// edge-label toggle + a Select all / Deselect all header with an "x / y shown"
// count, then a checkable row per relation type. Controlled by the parent. Also
// lists the focused term's relations textually.
export default function OntologyRelationsBrowser({
  relTypes = [],
  activeRelTypes = null,        // Set<relType> | null = all
  onToggleRelType,
  onSelectAllRelTypes,
  onDeselectAllRelTypes,
  showEdgeLabels = false,
  onToggleEdgeLabels,
  focused = null,               // {id,code,name,system} | null
  systemColors = {},
}) {
  const isOn = rt => !activeRelTypes || activeRelTypes.has(rt);
  const shown = relTypes.filter(isOn).length;

  return (
    <SectionCard title="Relations" subtitle="Filter relation types in the graph and inspect a term's relations">
      {/* Edge-label display toggle, kept at the top with the relation controls. */}
      <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', cursor: 'pointer', fontSize: '0.82rem' }}>
        <input type="checkbox" checked={showEdgeLabels} onChange={() => onToggleEdgeLabels?.()} />
        Show relation labels
      </label>

      {relTypes.length > 0 && (
        <div className="flex-stack-sm">
          <div className="flex-between" style={{ gap: '0.5rem' }}>
            <span className="text-muted" style={{ fontSize: '0.78rem' }}>
              {shown} / {relTypes.length} relations shown
            </span>
            <span className="flex-row" style={{ gap: '0.4rem' }}>
              <button type="button" className="btn btn-glass" style={{ padding: '0.2rem 0.55rem', fontSize: '0.78rem' }} onClick={() => onSelectAllRelTypes?.()}>Select all</button>
              <button type="button" className="btn btn-glass" style={{ padding: '0.2rem 0.55rem', fontSize: '0.78rem' }} onClick={() => onDeselectAllRelTypes?.()}>Deselect all</button>
            </span>
          </div>
          {relTypes.map(rt => (
            <label key={rt} className="list-item-card" style={{ padding: 0, cursor: 'pointer' }}>
              <span className="ontology-system-head">
                <input type="checkbox" checked={isOn(rt)} onChange={() => onToggleRelType?.(rt)} />
                <span style={{ fontSize: '0.9rem' }}>{rt}</span>
              </span>
            </label>
          ))}
        </div>
      )}

      {focused
        ? <FocusedRelations term={focused} systemColors={systemColors} />
        : <StateMessage state="info" message="Select a term in the graph or systems browser to see its relations." />}
    </SectionCard>
  );
}

function FocusedRelations({ term, systemColors }) {
  const [relations, setRelations] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError('');
      setRelations(null);
      try {
        const res = await fetch(`${API_BASE}/api/ontology/term/${term.id}/relations`);
        const data = await res.json();
        if (!cancelled) setRelations((data.data || {}).relations || []);
      } catch (err) {
        if (!cancelled) { setError(err.message || 'Unable to load relations'); setRelations([]); }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [term.id]);

  return (
    <div className="glass-panel ontology-relations" style={{ marginTop: '0.5rem' }}>
      <div className="flex-row" style={{ gap: '0.4rem' }}>
        {systemColors[term.system] && (
          <span style={{ width: 12, height: 12, borderRadius: 3, background: systemColors[term.system], display: 'inline-block' }} />
        )}
        <strong>{term.code}</strong>
        {term.name && <span className="text-muted" style={{ fontSize: '0.8rem' }}>· {term.name}</span>}
      </div>

      <div style={{ marginTop: '0.6rem' }}>
        {loading && <StateMessage state="info" message="Loading relations…" />}
        {error && <StateMessage state="error" message={error} />}
        {!loading && relations && relations.length === 0 && (
          <StateMessage state="info" message="No relations for this term." />
        )}
        {!loading && relations && relations.length > 0 && (
          <div className="ontology-relation-grid">
            {relations.map((r, i) => (
              <div key={i} className="ontology-relation-row" title={r.name}>
                <span className="ontology-relation-dir">{r.direction === 'out' ? '→' : '←'}</span>
                <span className="status-badge status-active">{r.type}</span>
                <span className="text-muted" style={{ fontSize: '0.76rem' }}>{r.system}</span>
                <code className="inline-code-soft" style={{ margin: 0 }}>{r.code}</code>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
