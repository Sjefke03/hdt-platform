import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Search, CheckCircle, Circle, ChevronRight, Loader } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage } from './ui/UserUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Derived from the manifest definitions array
function definitionSummary(definitions = []) {
  const counts = { INPUT: 0, OUTPUT: 0, DIAGNOSIS: 0, ADVICE: 0 };
  for (const d of definitions) counts[d.type] = (counts[d.type] || 0) + 1;
  return Object.entries(counts)
    .filter(([, n]) => n > 0)
    .map(([t, n]) => `${n} ${t}`)
    .join(' · ');
}

export default function Models({ userId = 'user-001' }) {
  const navigate = useNavigate();
  const [models, setModels]               = useState([]);
  const [enrolledIds, setEnrolledIds]     = useState(new Set());
  const [loading, setLoading]             = useState(true);
  const [enrollingId, setEnrollingId]     = useState(null);
  const [unenrollingId, setUnenrollingId] = useState(null);
  const [searchQuery, setSearchQuery]     = useState('');
  const [error, setError]                 = useState(null);

  useEffect(() => { loadAll(); }, [userId]);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [modelsRes, enrollRes] = await Promise.all([
        fetch(`${API_BASE}/api/executables`),
        fetch(`${API_BASE}/api/user/enrollments?user_id=${encodeURIComponent(userId)}`),
      ]);
      const modelsData = await modelsRes.json();
      const enrollData = await enrollRes.json();
      setModels(modelsData.executables || []);
      setEnrolledIds(new Set((enrollData.enrollments || []).map(e => e.executable_id)));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleUnenroll(executable_id) {
    setUnenrollingId(executable_id);
    try {
      await fetch(
        `${API_BASE}/api/user/enrollment?user_id=${encodeURIComponent(userId)}&executable_id=${encodeURIComponent(executable_id)}`,
        { method: 'DELETE' }
      );
      setEnrolledIds(prev => {
        const next = new Set(prev);
        next.delete(executable_id);
        return next;
      });
    } catch (err) {
      console.error('Unenroll failed', err);
    } finally {
      setUnenrollingId(null);
    }
  }

  async function handleEnroll(model) {
    setEnrollingId(model.executable_id);
    try {
      const triggerDefs = (model.definitions || []).filter(
        d => d.type === 'INPUT' && d.trigger === true
      );
      const triggerCodes = triggerDefs.length > 0
        ? triggerDefs.map(d => d.ontology_term_code)
        : (model.definitions || []).filter(d => d.type === 'INPUT').map(d => d.ontology_term_code);
      await fetch(`${API_BASE}/api/user/enroll`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: userId,
          executable_id: model.executable_id,
          trigger_codes: triggerCodes,
          manifest: model,
        }),
      });
      setEnrolledIds(prev => new Set([...prev, model.executable_id]));
    } catch (err) {
      console.error('Enroll failed', err);
    } finally {
      setEnrollingId(null);
    }
  }

  const filtered = models.filter(m =>
    !searchQuery ||
    (m.name || '').toLowerCase().includes(searchQuery.toLowerCase()) ||
    (m.executable_id || '').toLowerCase().includes(searchQuery.toLowerCase())
  );

  // ── render ─────────────────────────────────────────────────────────────────
  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Executables"
        subtitle="Browse available predictive models and enroll to run them."
        actions={
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', background: 'var(--surface-light)', border: '1px solid var(--surface-border-light)', borderRadius: 'var(--radius-md)', padding: '0.4rem 0.75rem' }}>
            <Search size={14} className="text-muted" />
            <input
              type="text"
              placeholder="Search models…"
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              style={{ background: 'transparent', border: 'none', outline: 'none', color: 'inherit', fontSize: '0.85rem', width: '180px' }}
            />
          </div>
        }
      />

      <SectionCard>
        {loading && <StateMessage state="info" message="Loading models..." />}
        {!loading && error && <StateMessage state="error" message={`Could not load models: ${error}`} />}
        {!loading && !error && filtered.length === 0 && (
          <StateMessage state="info" message={searchQuery ? 'No models match your search.' : 'No models registered yet.'} />
        )}

        {/* Model cards */}
        {!loading && filtered.length > 0 && (
          <div className="stack-sm">
          {filtered.map(model => {
            const enrolled = enrolledIds.has(model.executable_id);
            const enrolling = enrollingId === model.executable_id;
            const unenrolling = unenrollingId === model.executable_id;
            return (
              <div
                key={model.executable_id}
                className="glass-panel glass"
                style={{ display: 'flex', alignItems: 'flex-start', gap: '1rem', padding: '1rem 1.25rem' }}
              >
                {/* Status icon */}
                <div style={{ paddingTop: '0.15rem', color: enrolled ? 'var(--primary-color)' : 'var(--border-strong)', flexShrink: 0 }}>
                  {enrolled ? <CheckCircle size={20} /> : <Circle size={20} />}
                </div>

                {/* Model info */}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '1rem' }}>{model.name || model.executable_id}</strong>
                    <span className="text-muted" style={{ fontSize: '0.8rem' }}>v{model.version}</span>
                    {enrolled && (
                      <span className="status-badge status-active" style={{ fontSize: '0.72rem' }}>enrolled</span>
                    )}
                  </div>
                  {model.description && (
                    <p className="text-muted" style={{ margin: '0.3rem 0 0.4rem', fontSize: '0.84rem', lineHeight: 1.4 }}>
                      {model.description}
                    </p>
                  )}
                  <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', fontSize: '0.75rem', opacity: 0.6 }}>
                    <code>{model.image_uri}</code>
                    {model.ontology_version_tag && <span>ontology: {model.ontology_version_tag}</span>}
                    {model.definitions?.length > 0 && <span>{definitionSummary(model.definitions)}</span>}
                  </div>
                </div>

                {/* Actions */}
                <div style={{ display: 'flex', gap: '0.5rem', flexShrink: 0, alignItems: 'center' }}>
                  {enrolled && (
                    <button
                      className="btn btn-glass"
                      style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}
                      onClick={() => navigate(`/executables/${model.executable_id}`)}
                    >
                      Open <ChevronRight size={14} />
                    </button>
                  )}
                  <button
                    className="btn btn-glass"
                    disabled={enrolling}
                    style={{ fontSize: '0.85rem', minWidth: '80px' }}
                    onClick={() => handleEnroll(model)}
                  >
                    {enrolling
                      ? <Loader size={13} style={{ animation: 'spin 1s linear infinite' }} />
                      : enrolled ? 'Update' : 'Enroll'}
                  </button>
                  {enrolled && (
                    <button
                      className="btn btn-glass"
                      disabled={unenrolling}
                      style={{ fontSize: '0.85rem', minWidth: '80px', color: 'var(--danger)', borderColor: 'var(--danger)' }}
                      onClick={() => handleUnenroll(model.executable_id)}
                    >
                      {unenrolling
                        ? <Loader size={13} style={{ animation: 'spin 1s linear infinite' }} />
                        : 'Unenroll'}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
          </div>
        )}
      </SectionCard>
    </div>
  );
}
