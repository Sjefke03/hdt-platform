import React, { useEffect, useState } from 'react';
import { ChevronRight, ChevronDown, Plus } from 'lucide-react';
import { SectionCard, StateMessage, Modal } from './ui/AdminUI';

const API_BASE = import.meta.env.VITE_API_URL || '';
const PAGE_SIZE = 25;
const DATA_TYPES = ['SCALAR', 'TIME_SERIES', 'CATEGORICAL', 'BOOLEAN', 'CONCEPT'];
const TERM_CLASSES = ['OBSERVABLE', 'STRUCTURAL', 'CONCEPT'];

// Term browser that drives the sibling graph as a filter/highlighter:
//  - each system has a visibility checkbox (filters which systems the graph shows)
//  - expanding a system lazily loads its terms (scoped, searchable, paginated)
//  - clicking a term focuses it -> the graph highlights its node + neighborhood,
//    and the relations panel lists its relations textually.
// Controlled by the parent: `activeSystems` (Set<name>|null), `focused` (term),
// `systemColors` (name->color for swatches), plus the onToggle/onFocus callbacks.
export default function OntologySystemBrowser({
  activeSystems = null,
  onToggleSystem,
  onSelectAll,
  onDeselectAll,
  focused = null,
  onFocusTerm,
  systemColors = {},
  onChanged,
}) {
  const [systems, setSystems] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState({});   // system_id -> bool

  useEffect(() => {
    (async () => {
      setLoading(true);
      setError('');
      try {
        const res = await fetch(`${API_BASE}/api/ontology/systems`);
        const data = await res.json();
        setSystems(data.data || []);
      } catch (err) {
        setError(err.message || 'Unable to load ontology systems');
        setSystems([]);
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const isOn = name => !activeSystems || activeSystems.has(name);

  return (
    <SectionCard title="Ontology Systems" subtitle="Filter the graph by system, find a term to highlight it">
      {error && <StateMessage state="error" message={error} />}
      {loading && <StateMessage state="info" message="Loading systems…" />}
      {!loading && systems && systems.length === 0 && (
        <StateMessage state="info" message="No ontology systems found. Upload an ontology system to get started." />
      )}
      {systems && systems.length > 0 && (
        <div className="flex-stack-sm">
          <div className="flex-between" style={{ gap: '0.5rem' }}>
            <span className="text-muted" style={{ fontSize: '0.78rem' }}>
              {systems.filter(s => isOn(s.name)).length} / {systems.length} systems shown
            </span>
            <span className="flex-row" style={{ gap: '0.4rem' }}>
              <button type="button" className="btn btn-glass" style={{ padding: '0.2rem 0.55rem', fontSize: '0.78rem' }} onClick={() => onSelectAll?.()}>Select all</button>
              <button type="button" className="btn btn-glass" style={{ padding: '0.2rem 0.55rem', fontSize: '0.78rem' }} onClick={() => onDeselectAll?.()}>Deselect all</button>
            </span>
          </div>
          {systems.map(sys => (
            <SystemSection
              key={sys.id}
              system={sys}
              visible={isOn(sys.name)}
              onToggleVisible={() => onToggleSystem?.(sys.name)}
              swatch={systemColors[sys.name]}
              open={!!expanded[sys.id]}
              onToggleOpen={() => setExpanded(p => ({ ...p, [sys.id]: !p[sys.id] }))}
              focusedId={focused?.id || null}
              onFocusTerm={onFocusTerm}
              onChanged={onChanged}
            />
          ))}
        </div>
      )}
    </SectionCard>
  );
}

function SystemSection({ system, visible, onToggleVisible, swatch, open, onToggleOpen, focusedId, onFocusTerm, onChanged }) {
  const [terms, setTerms] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(0);
  const [reloadKey, setReloadKey] = useState(0);   // bumped after adding a term
  const [count, setCount] = useState(system.term_count);
  const [addOpen, setAddOpen] = useState(false);

  // (Re)load terms when opened, searched, paged, or after a term is added.
  // Debounce only when typing.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const run = async () => {
      setLoading(true);
      setError('');
      try {
        const params = new URLSearchParams({ search, limit: PAGE_SIZE, offset: page * PAGE_SIZE });
        const res = await fetch(`${API_BASE}/api/ontology/system/${system.id}/terms?${params}`);
        const data = await res.json();
        if (cancelled) return;
        const payload = data.data || {};
        setTerms(payload.terms || []);
        setTotal(payload.total || 0);
      } catch (err) {
        if (!cancelled) { setError(err.message || 'Unable to load terms'); setTerms([]); }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    const t = setTimeout(run, search ? 300 : 0);
    return () => { cancelled = true; clearTimeout(t); };
  }, [open, search, page, system.id, reloadKey]);

  function onSearchChange(v) { setSearch(v); setPage(0); }

  // After a term is added: bump the count, reset to the unfiltered first page, reload
  // this section's terms, and ask the parent to reload the graph so the new node shows.
  function handleTermCreated() {
    setCount(c => c + 1);
    setSearch('');
    setPage(0);
    setReloadKey(k => k + 1);
    onChanged?.();
  }

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <div className="list-item-card" style={{ padding: 0 }}>
      <div className="ontology-system-head">
        <input
          type="checkbox"
          checked={visible}
          onChange={onToggleVisible}
          onClick={e => e.stopPropagation()}
          title="Show this system in the graph"
        />
        {swatch && <span style={{ width: 12, height: 12, borderRadius: 3, background: swatch, display: 'inline-block', flexShrink: 0 }} />}
        <button type="button" className="ontology-system-toggle" onClick={onToggleOpen}>
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          <strong>{system.name}</strong>
          <span className="text-muted" style={{ fontSize: '0.82rem' }}>v{system.version}</span>
          <span className="status-badge status-active" style={{ marginLeft: 'auto' }}>
            {count} term{count !== 1 ? 's' : ''}
          </span>
        </button>
      </div>

      {open && (
        <div style={{ padding: '0 1rem 1rem' }}>
          <div className="flex-row" style={{ gap: '0.5rem', marginBottom: '0.75rem' }}>
            <input
              type="text"
              placeholder="Search code or name…"
              value={search}
              onChange={e => onSearchChange(e.target.value)}
              style={{ flex: 1, minWidth: 0 }}
            />
            <button
              type="button"
              className="btn btn-glass"
              onClick={() => setAddOpen(true)}
              style={{ flexShrink: 0, display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}
              title="Add a term to this system"
            >
              <Plus size={14} /> Add term
            </button>
          </div>

          <AddTermModal
            open={addOpen}
            onClose={() => setAddOpen(false)}
            system={system}
            onCreated={handleTermCreated}
          />

          {error && <StateMessage state="error" message={error} />}
          {loading && <StateMessage state="info" message="Loading terms…" />}
          {!loading && terms && terms.length === 0 && (
            <StateMessage state="info" message={search ? 'No terms match your search.' : 'No terms in this system.'} />
          )}

          {!loading && terms && terms.length > 0 && (
            <div className="table-container">
              <table>
                <thead><tr><th>Code</th><th>Name</th><th>Type</th></tr></thead>
                <tbody>
                  {terms.map(t => (
                    <tr
                      key={t.id}
                      onClick={() => onFocusTerm?.(
                        focusedId === t.id
                          ? null
                          : { id: t.id, code: t.code, name: t.display_name, system: system.name },
                      )}
                      style={{ cursor: 'pointer', background: focusedId === t.id ? 'var(--accent-bg)' : undefined }}
                    >
                      <td><code className="inline-code-soft" style={{ margin: 0 }}>{t.code}</code></td>
                      <td>{t.display_name}</td>
                      <td><span className="status-badge status-active">{t.data_type}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {!loading && pageCount > 1 && (
            <div className="flex-row" style={{ justifyContent: 'center', gap: '0.75rem', marginTop: '0.75rem' }}>
              <button className="btn btn-glass" disabled={page === 0} onClick={() => setPage(p => p - 1)}>‹ Prev</button>
              <span className="text-muted" style={{ fontSize: '0.82rem' }}>Page {page + 1} / {pageCount}</span>
              <button className="btn btn-glass" disabled={page >= pageCount - 1} onClick={() => setPage(p => p + 1)}>Next ›</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Modal form for manually adding a single term to a system (= ontology version).
// POSTs to the existing create-term endpoint; surfaces backend errors (e.g. a
// duplicate code, which violates the term's UNIQUE(system_id, code) constraint).
function AddTermModal({ open, onClose, system, onCreated }) {
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [dataType, setDataType] = useState(DATA_TYPES[0]);
  const [termClass, setTermClass] = useState(TERM_CLASSES[0]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  // Reset the form whenever it (re)opens.
  useEffect(() => {
    if (open) {
      setCode(''); setName(''); setDataType(DATA_TYPES[0]); setTermClass(TERM_CLASSES[0]);
      setError(''); setSubmitting(false);
    }
  }, [open]);

  async function submit(e) {
    e.preventDefault();
    if (!code.trim()) { setError('Code is required.'); return; }
    setSubmitting(true);
    setError('');
    try {
      const res = await fetch(`${API_BASE}/api/ontology/version/${system.id}/terms`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ payload: {
          code: code.trim(),
          display_name: name.trim(),
          data_type: dataType,
          term_class: termClass,
        } }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        setError(data.error || `Request failed (${res.status})`);
        return;
      }
      onCreated?.();
      onClose?.();
    } catch (err) {
      setError(err.message || 'Unable to add term');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Add term"
      subtitle={system ? `to ${system.name} v${system.version}` : ''}
      width={460}
    >
      <form className="form-stack" onSubmit={submit}>
        <label className="field-label">
          Code
          <input
            type="text"
            value={code}
            onChange={e => setCode(e.target.value)}
            placeholder="e.g. HDT-GLUCOSE-FASTING"
            autoFocus
            style={{ width: '100%' }}
          />
        </label>
        <label className="field-label">
          Name
          <input
            type="text"
            value={name}
            onChange={e => setName(e.target.value)}
            placeholder="Display name (defaults to the code)"
            style={{ width: '100%' }}
          />
        </label>
        <label className="field-label">
          Data type
          <select value={dataType} onChange={e => setDataType(e.target.value)} style={{ width: '100%' }}>
            {DATA_TYPES.map(d => <option key={d} value={d}>{d}</option>)}
          </select>
        </label>
        <label className="field-label">
          Term class
          <select value={termClass} onChange={e => setTermClass(e.target.value)} style={{ width: '100%' }}>
            {TERM_CLASSES.map(c => <option key={c} value={c}>{c}</option>)}
          </select>
        </label>
        {error && <StateMessage state="error" message={error} />}
        <div className="flex-row" style={{ justifyContent: 'flex-end', gap: '0.5rem' }}>
          <button type="button" className="btn btn-glass" onClick={onClose} disabled={submitting}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={submitting}>{submitting ? 'Adding…' : 'Add term'}</button>
        </div>
      </form>
    </Modal>
  );
}
