import React, { useState, useEffect } from 'react';
import { PageHeader, SectionCard, StateMessage, JsonBlock, ReloadButton } from './ui/UserUI';
import ExecutableOutputVisualizer from './ExecutableOutputVisualizer';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function ExecutableRunPanel({ userId = 'user-001' }) {
  const [runs, setRuns] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState({});

  async function load() {
    setLoading(true);
    setError('');
    try {
      const res = await fetch(`${API_BASE}/api/user/runs?user_id=${encodeURIComponent(userId)}`);
      if (!res.ok) throw new Error(`Unable to load runs (HTTP ${res.status})`);
      const data = await res.json();
      setRuns(data.runs || []);
    } catch (err) {
      setError(err.message || 'Unable to load model run history');
      setRuns([]);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, [userId]);

  function toggleExpand(run_id) {
    setExpanded(prev => ({ ...prev, [run_id]: !prev[run_id] }));
  }

  const actions = <ReloadButton onClick={load} loading={loading}>Refresh</ReloadButton>;

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Executable Run History"
        subtitle={<>Historical results for user <code>{userId}</code></>}
        actions={actions}
      />

      <SectionCard title="Run Data" subtitle="Recent executions initiated by your user account.">
        {error && <StateMessage state="error" message={error} />}

        {runs === null ? (
          <StateMessage state="info" message="Loading executable runs..." />
        ) : runs.length === 0 ? (
          <StateMessage state="info" message="No executable runs recorded yet." />
        ) : (
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  {['Run ID', 'Model', 'Status', 'Type', 'Run At', ''].map(h => (
                    <th key={h} style={{ textAlign: 'left', opacity: 0.7, padding: '0.5rem 1rem' }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {runs.map(run => (
                  <React.Fragment key={run.run_id}>
                    <tr className="hover-lift" onClick={() => toggleExpand(run.run_id)} style={{ cursor: 'pointer' }}>
                      <td style={{ fontFamily: 'monospace', fontSize: '0.85rem', padding: '0.8rem 1rem' }}>{run.run_id}</td>
                      <td style={{ padding: '0.8rem 1rem' }}>{run.executable_id}</td>
                      <td style={{ padding: '0.8rem 1rem' }}>
                        <span className={`status-badge ${run.status === 'ok' ? 'status-active' : 'status-warning'}`}>
                          {run.status}
                        </span>
                      </td>
                      <td style={{ padding: '0.8rem 1rem' }}><span style={{ fontSize: '0.85rem', opacity: 0.8, textTransform: 'capitalize' }}>{run.run_type}</span></td>
                      <td className="text-muted" style={{ fontSize: '0.85rem', padding: '0.8rem 1rem' }}>
                        {run.run_at ? new Date(run.run_at).toLocaleString() : '—'}
                      </td>
                      <td style={{ textAlign: 'right', padding: '0.8rem 1rem' }}>
                        {((run.outputs && Object.keys(run.outputs).length > 0) || run.error_msg) ? (
                          <button
                            className="btn btn-glass"
                            style={{ padding: '0.25rem 0.6rem', fontSize: '0.8rem', pointerEvents: 'none' }}
                          >
                            {expanded[run.run_id] ? 'Hide' : 'View'}
                          </button>
                        ) : (
                          <span className="text-muted">—</span>
                        )}
                      </td>
                    </tr>
                    {expanded[run.run_id] && (
                      <tr>
                        <td colSpan={6} style={{ padding: '1.5rem', background: 'var(--surface-2)', borderBottom: '1px solid var(--surface-border-light)' }}>
                          {run.error_msg && (
                            <div className="state-message state-error" style={{ marginBottom: (run.outputs && Object.keys(run.outputs).length > 0) ? '1rem' : 0 }}>
                              <strong>Error:</strong> {run.error_msg}
                            </div>
                          )}
                          {run.outputs && Object.keys(run.outputs).length > 0 && (
                            <div style={{ padding: '1rem', borderRadius: '12px', border: '1px solid var(--surface-2)' }}>
                              <h3 style={{ margin: '0 0 1.5rem 0', fontSize: '1.1rem', color: 'var(--text-main-light)' }}>Analysis Results</h3>
                              <ExecutableOutputVisualizer data={run.outputs} />
                              <div style={{ marginTop: '2.5rem', paddingTop: '1.5rem', borderTop: '1px solid var(--surface-2)' }}>
                                <h4 style={{ margin: '0 0 1rem 0', color: 'var(--text-muted-light)', fontSize: '0.9rem', fontWeight: 500 }}>Raw Output Payload</h4>
                                <JsonBlock value={run.outputs} />
                              </div>
                            </div>
                          )}
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>
    </div>
  );
}
