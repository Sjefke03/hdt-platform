import React, { useEffect, useState, useMemo } from 'react';
import { UploadCloud, Plus, X } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, FilterSelect, Pager, paginate } from './ui/UserUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

function nowIso() {
  return new Date().toISOString().slice(0, 16);
}

const inputStyle = {
  background: 'var(--surface)',
  border: '1px solid var(--border-strong)',
  borderRadius: 'var(--radius-md)',
  padding: '0.4rem 0.65rem',
  color: 'var(--fg)',
  fontSize: '0.88rem',
};

const btnPrimary = {
  display: 'inline-flex',
  alignItems: 'center',
  gap: '0.4rem',
  background: 'var(--accent)',
  color: 'var(--on-accent)',
  padding: '0.55rem 1.1rem',
  borderRadius: 'var(--radius-md)',
  border: 'none',
  cursor: 'pointer',
  fontSize: '0.88rem',
  fontWeight: 500,
};

// ─── Per-data-type input bodies ───────────────────────────────────────────────

function ScalarInput({ term, value, setValue, recordedAt, setRecordedAt }) {
  return (
    <>
      <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.85rem' }}>
        <span style={{ opacity: 0.7 }}>Value{term.unit ? ` (${term.unit})` : ''}</span>
        <input
          autoFocus
          style={{ ...inputStyle, width: '160px' }}
          type="number"
          step="any"
          value={value}
          onChange={e => setValue(e.target.value)}
          placeholder="e.g. 5.4"
        />
      </label>
      <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.85rem' }}>
        <span style={{ opacity: 0.7 }}>Timestamp</span>
        <input style={inputStyle} type="datetime-local" value={recordedAt} onChange={e => setRecordedAt(e.target.value)} />
      </label>
    </>
  );
}

function CategoricalInput({ term, value, setValue, recordedAt, setRecordedAt }) {
  return (
    <>
      <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.85rem' }}>
        <span style={{ opacity: 0.7 }}>Value</span>
        <input
          autoFocus
          style={{ ...inputStyle, width: '240px' }}
          type="text"
          value={value}
          onChange={e => setValue(e.target.value)}
          placeholder="e.g. HIGH"
        />
      </label>
      <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.85rem' }}>
        <span style={{ opacity: 0.7 }}>Timestamp</span>
        <input style={inputStyle} type="datetime-local" value={recordedAt} onChange={e => setRecordedAt(e.target.value)} />
      </label>
    </>
  );
}

function BooleanInput({ value, setValue, recordedAt, setRecordedAt }) {
  const on = value === 'true';
  return (
    <>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', fontSize: '0.9rem' }}>
        <div
          onClick={() => setValue(on ? 'false' : 'true')}
          style={{
            width: '42px', height: '24px', borderRadius: '12px', flexShrink: 0,
            background: on ? 'var(--primary-color)' : 'var(--border)',
            position: 'relative', cursor: 'pointer', transition: 'background 0.2s',
          }}
        >
          <div style={{
            position: 'absolute', top: '3px',
            left: on ? '21px' : '3px',
            width: '18px', height: '18px', borderRadius: '50%',
            background: '#fff', transition: 'left 0.2s',
          }} />
        </div>
        <span>{on ? 'True' : 'False'}</span>
      </div>
      <label style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem', fontSize: '0.85rem' }}>
        <span style={{ opacity: 0.7 }}>Timestamp</span>
        <input style={inputStyle} type="datetime-local" value={recordedAt} onChange={e => setRecordedAt(e.target.value)} />
      </label>
    </>
  );
}

function TimeSeriesInput({ term, rows, updateRow, addRow, removeRow }) {
  const cell = { ...inputStyle, width: '100%' };
  return (
    <div className="table-container">
      <table>
        <thead>
          <tr>
            {[`Value${term.unit ? ` (${term.unit})` : ''}`, 'Timestamp', ''].map(h => (
              <th key={h} style={{ padding: '0.3rem 0.5rem', textAlign: 'left', opacity: 0.6, fontWeight: 500, fontSize: '0.78rem' }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              <td style={{ padding: '0.25rem 0.35rem' }}>
                <input
                  type="number" step="any"
                  value={row.value}
                  onChange={e => updateRow(i, 'value', e.target.value)}
                  style={cell}
                  placeholder="5.4"
                  autoFocus={i === 0}
                />
              </td>
              <td style={{ padding: '0.25rem 0.35rem' }}>
                <input
                  type="datetime-local"
                  value={row.recordedAt}
                  onChange={e => updateRow(i, 'recordedAt', e.target.value)}
                  style={cell}
                />
              </td>
              <td style={{ padding: '0.25rem 0.35rem' }}>
                <button
                  type="button"
                  onClick={() => removeRow(i)}
                  disabled={rows.length === 1}
                  style={{ background: 'none', border: 'none', cursor: rows.length === 1 ? 'default' : 'pointer', color: 'rgba(255,100,100,0.6)', opacity: rows.length === 1 ? 0.3 : 1 }}
                >✕</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <button
        type="button"
        onClick={addRow}
        className="btn btn-glass"
        style={{ marginTop: '0.5rem', fontSize: '0.8rem', padding: '0.3rem 0.75rem', display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}
      >
        <Plus size={13} /> Add row
      </button>
    </div>
  );
}

// ─── Input Modal ──────────────────────────────────────────────────────────────
function InputModal({ term, onClose, onSuccess, userId }) {
  const [value, setValue] = useState(term.data_type === 'BOOLEAN' ? 'false' : '');
  const [recordedAt, setRecordedAt] = useState(nowIso());
  const [rows, setRows] = useState([{ value: '', recordedAt: nowIso() }]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  useEffect(() => {
    function onKey(e) { if (e.key === 'Escape') onClose(); }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  function updateRow(i, field, val) { setRows(rows.map((r, j) => j === i ? { ...r, [field]: val } : r)); }
  function addRow() { setRows([...rows, { value: '', recordedAt: nowIso() }]); }
  function removeRow(i) { if (rows.length > 1) setRows(rows.filter((_, j) => j !== i)); }

  async function handleSubmit(e) {
    e.preventDefault();
    setError(''); setNotice('');

    let entries;
    const dt = term.data_type;

    if (dt === 'TIME_SERIES') {
      if (rows.some(r => !r.value)) { setError('Fill in all values.'); return; }
      entries = rows.map(r => ({ value: parseFloat(r.value), recorded_at: new Date(r.recordedAt).toISOString() }));
    } else if (dt === 'BOOLEAN') {
      entries = [{ value: value === 'true', recorded_at: new Date(recordedAt).toISOString() }];
    } else {
      if (!value) { setError('Enter a value.'); return; }
      entries = [{ value: dt === 'SCALAR' ? parseFloat(value) : value, recorded_at: new Date(recordedAt).toISOString() }];
    }

    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/user/data`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, loinc_code: term.ontology_term_code, unit: term.unit || '', entries }),
      });
      const data = await res.json();
      setNotice(data.triggered ? `Saved. Model run triggered (${data.trigger_model}).` : `Saved ${entries.length} reading(s).`);
      setTimeout(() => { onSuccess(); onClose(); }, 1200);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
      style={{
        position: 'fixed', inset: 0, zIndex: 1000,
        background: 'rgba(0,0,0,0.55)', backdropFilter: 'blur(4px)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '1rem',
      }}
    >
      <div className="glass glass-panel" style={{ width: '100%', maxWidth: '520px', padding: '1.5rem', position: 'relative' }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', marginBottom: '1.25rem' }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1.05rem', fontWeight: 600 }}>{term.name}</h3>
            <div style={{ marginTop: '0.25rem', display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
              <code style={{ fontSize: '0.75rem', opacity: 0.55 }}>{term.ontology_term_code}</code>
              {term.unit && <span style={{ fontSize: '0.78rem', opacity: 0.65 }}>{term.unit}</span>}
              {term.data_type && <span className="status-badge" style={{ fontSize: '0.7rem', opacity: 0.7 }}>{term.data_type}</span>}
            </div>
          </div>
          <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'inherit', opacity: 0.55 }}>
            <X size={18} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="form-stack">
          {term.data_type === 'TIME_SERIES'
            ? <TimeSeriesInput term={term} rows={rows} updateRow={updateRow} addRow={addRow} removeRow={removeRow} />
            : term.data_type === 'BOOLEAN'
              ? <BooleanInput value={value} setValue={setValue} recordedAt={recordedAt} setRecordedAt={setRecordedAt} />
              : term.data_type === 'CATEGORICAL'
                ? <CategoricalInput term={term} value={value} setValue={setValue} recordedAt={recordedAt} setRecordedAt={setRecordedAt} />
                : <ScalarInput term={term} value={value} setValue={setValue} recordedAt={recordedAt} setRecordedAt={setRecordedAt} />
          }

          <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center', marginTop: '0.25rem' }}>
            <button type="submit" disabled={loading} style={{ ...btnPrimary, opacity: loading ? 0.7 : 1, cursor: loading ? 'not-allowed' : 'pointer' }}>
              <UploadCloud size={15} />{loading ? 'Saving…' : 'Submit'}
            </button>
            <button type="button" onClick={onClose} className="btn btn-glass" style={{ fontSize: '0.85rem' }}>Cancel</button>
          </div>

          {error && <StateMessage state="error" message={error} />}
          {notice && <StateMessage state="success" message={notice} />}
        </form>
      </div>
    </div>
  );
}

// ─── Observations Form ────────────────────────────────────────────────────────
function ObservationsForm({ inputTerms, onSuccess, userId }) {
  const [activeTerm, setActiveTerm] = useState(null);

  return (
    <>
      <SectionCard title="Observations" subtitle="Enter health data for your subscribed models.">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {inputTerms.map((term, i) => (
            <div
              key={term.ontology_term_code}
              style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '0.85rem 1rem', gap: '1rem',
                background: 'var(--surface-2)',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--border)',
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                  <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>{term.name}</span>
                  {term.required && (
                    <span style={{ width: '6px', height: '6px', borderRadius: '50%', background: 'var(--primary-color)', display: 'inline-block', flexShrink: 0 }} title="Required" />
                  )}
                </div>
                <div style={{ marginTop: '0.2rem', display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                  <code style={{ fontSize: '0.72rem', opacity: 0.45 }}>{term.ontology_term_code}</code>
                  {term.unit && <span style={{ fontSize: '0.75rem', opacity: 0.6 }}>{term.unit}</span>}
                  {term.data_type && <span className="status-badge" style={{ fontSize: '0.68rem', opacity: 0.55 }}>{term.data_type}</span>}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setActiveTerm(term)}
                style={{ ...btnPrimary, fontSize: '0.82rem', padding: '0.4rem 0.9rem', flexShrink: 0 }}
              >
                Enter
              </button>
            </div>
          ))}
        </div>
      </SectionCard>

      {activeTerm && (
        <InputModal term={activeTerm} userId={userId} onClose={() => setActiveTerm(null)} onSuccess={() => { setActiveTerm(null); onSuccess(); }} />
      )}
    </>
  );
}

function formatValue(val) {
  if (val === null || val === undefined) return '—';
  if (typeof val === 'object') return String(val.v ?? val.value ?? JSON.stringify(val));
  return String(val);
}

// ─── Recent Uploads ───────────────────────────────────────────────────────────
const UPLOADS_PAGE_SIZE = 10;

function RecentUploads({ refresh, inputTerms, userId }) {
  const [activeTab, setActiveTab] = useState(null);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);

  const filterOptions = useMemo(() => [
    { value: '', label: 'All types' },
    ...inputTerms.map(t => ({ value: t.ontology_term_code, label: t.name })),
  ], [inputTerms]);

  const termByCode = useMemo(() => {
    const m = {};
    for (const t of inputTerms) m[t.ontology_term_code] = t;
    return m;
  }, [inputTerms]);

  useEffect(() => {
    setLoading(true);
    setPage(1);
    const params = new URLSearchParams({ user_id: userId, limit: 200 });
    if (activeTab) params.append('loinc_code', activeTab);
    fetch(`${API_BASE}/api/user/data?${params}`)
      .then(r => r.json())
      .then(data => setRows(data.rows || []))
      .catch(() => setRows([]))
      .finally(() => setLoading(false));
  }, [activeTab, refresh, userId]);

  const { rows: pageRows, pageCount, page: safePage } = paginate(rows, page, UPLOADS_PAGE_SIZE);

  return (
    <SectionCard
      title="Recent Uploads"
      subtitle="Latest telemetry entries across all data types."
      actions={
        <FilterSelect
          options={filterOptions}
          value={activeTab ?? ''}
          onChange={val => setActiveTab(val || null)}
          placeholder="Search data types…"
          ariaLabel="Filter uploads by data type"
        />
      }
    >
      {loading && <p className="text-muted" style={{ fontSize: '0.85rem' }}>Loading…</p>}
      {!loading && rows.length === 0 && <p className="text-muted" style={{ fontSize: '0.85rem' }}>No uploads yet.</p>}
      {!loading && rows.length > 0 && (
        <>
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  {['Type', 'Value', 'Unit', 'Time'].map(h => (
                    <th key={h} style={{ padding: '0.3rem 0.6rem', textAlign: 'left', opacity: 0.6, fontWeight: 500, fontSize: '0.78rem' }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {pageRows.map(row => (
                  <tr key={row.id}>
                    <td style={{ padding: '0.3rem 0.6rem', fontSize: '0.84rem' }}>
                      <span className="status-badge" style={{ fontSize: '0.75rem' }}>{termByCode[row.loinc_code]?.name ?? row.loinc_code}</span>
                    </td>
                    <td style={{ padding: '0.3rem 0.6rem', fontSize: '0.84rem', fontFamily: 'monospace' }}>{formatValue(row.value)}</td>
                    <td style={{ padding: '0.3rem 0.6rem', fontSize: '0.84rem', opacity: 0.65 }}>{row.unit || termByCode[row.loinc_code]?.unit || '—'}</td>
                    <td style={{ padding: '0.3rem 0.6rem', fontSize: '0.82rem', opacity: 0.7 }}>{row.timestamp ? new Date(row.timestamp).toLocaleString() : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager page={safePage} pageCount={pageCount} total={rows.length} onPage={setPage} />
        </>
      )}
    </SectionCard>
  );
}

// ─── Page ─────────────────────────────────────────────────────────────────────
export default function DataUpload({ userId = 'user-001' }) {
  const [loadingData, setLoadingData] = useState(true);
  const [enrollments, setEnrollments] = useState([]);
  const [models, setModels] = useState([]);
  const [services, setServices] = useState([]);
  const [fetchError, setFetchError] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    setLoadingData(true);
    setFetchError('');
    Promise.all([
      fetch(`${API_BASE}/api/user/enrollments?user_id=${encodeURIComponent(userId)}`).then(r => r.json()),
      fetch(`${API_BASE}/api/executables`).then(r => r.json()),
      fetch(`${API_BASE}/api/services`).then(r => r.json()),
    ])
      .then(([enrollData, modelData, svcData]) => {
        setEnrollments(enrollData.enrollments || []);
        setModels(modelData.executables || []);
        setServices(svcData.services || []);
      })
      .catch(err => setFetchError(String(err)))
      .finally(() => setLoadingData(false));
  }, [userId]);

  const inputTerms = useMemo(() => {
    const modelBySlug = {};
    for (const m of models) modelBySlug[m.executable_id] = m;

    const serviceBySlug = {};
    for (const s of services) serviceBySlug[s.name] = s;

    const enrolledSlugs = new Set(enrollments.map(e => e.executable_id));

    const seen = new Set();
    const terms = [];

    function collect(model) {
      for (const def of model.definitions ?? []) {
        if (def.type === 'INPUT' && def.data_type !== 'CONCEPT' && !seen.has(def.ontology_term_code)) {
          seen.add(def.ontology_term_code);
          terms.push(def);
        }
      }
    }

    for (const slug of enrolledSlugs) {
      if (modelBySlug[slug]) {
        collect(modelBySlug[slug]);
      } else {
        const svc = serviceBySlug[slug];
        if (svc?.workflow_definition?.steps) {
          for (const step of Object.values(svc.workflow_definition.steps)) {
            const runSlug = (step.run || '').split(':')[0];
            if (runSlug && modelBySlug[runSlug]) collect(modelBySlug[runSlug]);
          }
        }
      }
    }
    return terms;
  }, [enrollments, models, services]);

  function refresh() { setRefreshKey(k => k + 1); }

  return (
    <div className="page-container">
      <PageHeader title="Data Upload" subtitle="Log health observations for your active model subscriptions." />

      {loadingData && <StateMessage state="info" message="Loading subscriptions…" />}
      {!loadingData && fetchError && <StateMessage state="error" message={`Could not load subscriptions: ${fetchError}`} />}

      {!loadingData && !fetchError && inputTerms.length === 0 && (
        <SectionCard>
          <StateMessage state="info" message="No active model subscriptions found. Enrol in a model or service to see input fields here." />
        </SectionCard>
      )}

      {!loadingData && (
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(300px, 1.1fr) minmax(300px, 1fr)', gap: '1.5rem', alignItems: 'start' }}>
          <div>
            {inputTerms.length > 0
              ? <ObservationsForm inputTerms={inputTerms} onSuccess={refresh} userId={userId} />
              : <SectionCard title="Observations" subtitle="No input terms available." />
            }
          </div>
          <div>
            <RecentUploads refresh={refreshKey} inputTerms={inputTerms} userId={userId} />
          </div>
        </div>
      )}
    </div>
  );
}
