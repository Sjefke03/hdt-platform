import React, { useState, useEffect } from 'react';
import {
  Activity, CheckCircle2, Timer, Cpu, Workflow, Package,
  ChevronRight, ChevronDown,
} from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, JsonBlock, StatCard, Pager, paginate } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';

const API_BASE = import.meta.env.VITE_API_URL || '';

// ── formatting helpers ────────────────────────────────────────────────────────
const fmtMs = (ms) =>
  ms == null ? '—' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`;

function fmtDuration(ms) {
  if (!ms) return '0 s';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

const fmtPct = (rate) => (rate == null ? '—' : `${Math.round(rate * 100)}%`);
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString() : '—');

const statusClass = (st) =>
  st === 'COMPLETED' ? 'status-active' : st === 'FAILED' ? 'status-error' : 'status-warning';

const rateClass = (rate) =>
  rate == null ? '' : rate >= 0.95 ? 'status-ok' : rate >= 0.5 ? 'status-warning' : 'status-error';

// ── small presentational pieces ───────────────────────────────────────────────
const Rate = ({ rate, completed, failed }) => (
  <span className={`status-badge ${rateClass(rate)}`} title={`${completed ?? 0} ok · ${failed ?? 0} failed`}>
    {fmtPct(rate)}
  </span>
);

export default function ExecutableRuns() {
  const [stats, setStats] = useState(null);
  const [runs, setRuns] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState({});   // raw run row → outputs/error
  const [openSvc, setOpenSvc] = useState({});      // service row → per-executable breakdown
  const [section, setSection] = useState('service');
  const [page, setPage] = useState(1);

  async function load() {
    setLoading(true);
    setError('');
    try {
      const [statsRes, runsRes] = await Promise.all([
        fetch(`${API_BASE}/api/executable-run-stats`),
        fetch(`${API_BASE}/api/executable-runs`),
      ]);
      const statsJson = await statsRes.json().catch(() => ({}));
      const runsJson = await runsRes.json().catch(() => ({}));
      setStats(statsJson.stats || null);
      setRuns(runsJson.runs || []);
      if (!statsJson.stats) {
        setError(statsJson.error === 'timeout'
          ? 'Aggregated metrics timed out — is the management data manager running?'
          : 'Aggregated metrics were unavailable; showing the raw run log only.');
      }
    } catch (err) {
      setError(err.message || 'Unable to load execution history');
      setStats(null);
      setRuns([]);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  const toggleRun = (id) => setExpanded(p => ({ ...p, [id]: !p[id] }));
  const toggleSvc = (id) => setOpenSvc(p => ({ ...p, [id]: !p[id] }));
  const selectSection = (key) => { setSection(key); setPage(1); };

  const o = stats?.overall;
  const services = stats?.services || [];
  const models = stats?.executables || [];
  const runList = runs || [];
  const loadingFirst = stats === null && runs === null;

  const SECTIONS = [
    { key: 'service', label: 'By Service', count: services.length },
    { key: 'model', label: 'By Executable', count: models.length },
    { key: 'recent', label: 'Recent Runs', count: runList.length },
  ];

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Executable Performance"
        subtitle="Aggregated metrics across services and executables, plus the raw recent execution log"
        actions={<ReloadButton onClick={load} loading={loading}>Refresh</ReloadButton>}
      />

      {error && <StateMessage state={stats ? 'warning' : 'error'} message={error} />}

      {/* ── overview metric cards ───────────────────────────────────────── */}
      <div className="grid-cards">
        <StatCard icon={<Activity color="var(--primary-color)" size={30} />} label="Total Runs"
          value={o ? o.total : '—'} sub={o ? `${o.completed} completed · ${o.failed} failed` : 'Loading…'} />
        <StatCard icon={<CheckCircle2 color="#2ecc71" size={30} />} label="Success Rate"
          value={o ? fmtPct(o.success_rate) : '—'} sub={o ? `${o.completed} of ${o.total} runs` : 'Loading…'} />
        <StatCard icon={<Timer color="#1abc9c" size={30} />} label="Avg Execution"
          value={o ? fmtMs(o.avg_ms) : '—'} sub={o ? `min ${fmtMs(o.min_ms)} · max ${fmtMs(o.max_ms)}` : 'Loading…'} />
        <StatCard icon={<Cpu color="#f1c40f" size={30} />} label="Total Compute"
          value={o ? fmtDuration(o.total_ms) : '—'} sub={o ? `across ${o.total} runs` : 'Loading…'} />
        <StatCard icon={<Workflow color="#9b59b6" size={30} />} label="Services"
          value={o ? services.length : '—'} sub="with recorded runs" />
        <StatCard icon={<Package color="#e67e22" size={30} />} label="Executables"
          value={o ? models.length : '—'} sub="executed at least once" />
      </div>

      {/* ── section selector ────────────────────────────────────────────── */}
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {SECTIONS.map(s => (
          <button
            key={s.key}
            className={`btn ${section === s.key ? 'btn-primary' : 'btn-glass'}`}
            onClick={() => selectSection(s.key)}
          >
            {s.label}{!loadingFirst ? ` (${s.count})` : ''}
          </button>
        ))}
      </div>

      {/* ── By Service ──────────────────────────────────────────────────── */}
      {section === 'service' && (
        <SectionCard
          title="By Service"
          subtitle="Run volume, success, and timing per service — expand a row to see which executables it runs and how often"
        >
          {loadingFirst ? (
            <StateMessage state="info" message="Loading service metrics…" />
          ) : services.length === 0 ? (
            <StateMessage state="info" message="No service-attributed runs recorded yet." />
          ) : (() => {
            const { rows, pageCount, page: cur } = paginate(services, page);
            return (
              <>
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        {['', 'Service', 'Runs', 'Success', 'Avg', 'Total time', 'Executables', 'Last run'].map((h, i) => (
                          <th key={i}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map(svc => (
                        <React.Fragment key={svc.service_id}>
                          <tr className="hover-lift" style={{ cursor: 'pointer' }} onClick={() => toggleSvc(svc.service_id)}>
                            <td style={{ width: 28 }}>
                              {openSvc[svc.service_id] ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                            </td>
                            <td style={{ fontWeight: 600 }}>{svc.service_name}</td>
                            <td>{svc.runs}</td>
                            <td><Rate rate={svc.success_rate} completed={svc.completed} failed={svc.failed} /></td>
                            <td>{fmtMs(svc.avg_ms)}</td>
                            <td>{fmtDuration(svc.total_ms)}</td>
                            <td>{svc.distinct_models}</td>
                            <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtDate(svc.last_run)}</td>
                          </tr>
                          {openSvc[svc.service_id] && (
                            <tr>
                              <td colSpan={8} style={{ padding: '0 1rem 1rem 2.5rem' }}>
                                <table style={{ width: '100%' }}>
                                  <thead>
                                    <tr>
                                      {['Executable', 'Runs', 'Completed', 'Failed', 'Avg', 'Last run'].map(h => <th key={h}>{h}</th>)}
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {(svc.executables || []).map(m => (
                                      <tr key={m.executable_id}>
                                        <td>{m.executable_name}</td>
                                        <td>{m.runs}</td>
                                        <td>{m.completed}</td>
                                        <td>{m.failed}</td>
                                        <td>{fmtMs(m.avg_ms)}</td>
                                        <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtDate(m.last_run)}</td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      ))}
                    </tbody>
                  </table>
                </div>
                <Pager page={cur} pageCount={pageCount} total={services.length} onPage={setPage} />
              </>
            );
          })()}
        </SectionCard>
      )}

      {/* ── By Executable ───────────────────────────────────────────────── */}
      {section === 'model' && (
        <SectionCard title="By Executable" subtitle="Aggregated across every service that runs the executable">
          {loadingFirst ? (
            <StateMessage state="info" message="Loading executable metrics…" />
          ) : models.length === 0 ? (
            <StateMessage state="info" message="No executable runs recorded yet." />
          ) : (() => {
            const { rows, pageCount, page: cur } = paginate(models, page);
            return (
              <>
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        {['Executable', 'Runs', 'Completed', 'Failed', 'Success', 'Avg', 'Min', 'Max', 'Last run'].map(h => (
                          <th key={h}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map(m => (
                        <tr key={m.executable_id} className="hover-lift">
                          <td style={{ fontWeight: 600 }}>{m.executable_name}</td>
                          <td>{m.runs}</td>
                          <td>{m.completed}</td>
                          <td>{m.failed}</td>
                          <td><Rate rate={m.success_rate} completed={m.completed} failed={m.failed} /></td>
                          <td>{fmtMs(m.avg_ms)}</td>
                          <td>{fmtMs(m.min_ms)}</td>
                          <td>{fmtMs(m.max_ms)}</td>
                          <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtDate(m.last_run)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <Pager page={cur} pageCount={pageCount} total={models.length} onPage={setPage} />
              </>
            );
          })()}
        </SectionCard>
      )}

      {/* ── Recent Runs (raw log) ───────────────────────────────────────── */}
      {section === 'recent' && (
        <SectionCard title="Recent Runs" subtitle="Most recent raw execution records — expand to inspect outputs and errors">
          {runs === null ? (
            <StateMessage state="info" message="Loading recent runs…" />
          ) : runList.length === 0 ? (
            <StateMessage state="info" message="No executable runs recorded yet." />
          ) : (() => {
            const { rows, pageCount, page: cur } = paginate(runList, page);
            return (
              <>
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        {['Run ID', 'Executable', 'Service', 'Status', 'Exec', 'Run At', 'Outputs'].map(h => <th key={h}>{h}</th>)}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map(run => {
                        const hasDetail = (run.outputs && Object.keys(run.outputs).length > 0) || run.error_msg;
                        return (
                          <React.Fragment key={run.run_id}>
                            <tr className="hover-lift">
                              <td style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}>{run.run_id?.slice(0, 8)}</td>
                              <td>{run.executable_id}</td>
                              <td className="text-muted">{run.service || '—'}</td>
                              <td><span className={`status-badge ${statusClass(run.status)}`}>{run.status}</span></td>
                              <td>{fmtMs(run.execution_ms)}</td>
                              <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtDate(run.run_at)}</td>
                              <td>
                                {hasDetail ? (
                                  <button className="btn btn-glass" style={{ padding: '0.25rem 0.6rem', fontSize: '0.8rem' }}
                                    onClick={() => toggleRun(run.run_id)}>
                                    {expanded[run.run_id] ? 'Hide' : 'Show'}
                                  </button>
                                ) : <span className="text-muted">—</span>}
                              </td>
                            </tr>
                            {expanded[run.run_id] && (
                              <tr>
                                <td colSpan={7} style={{ padding: '0 1rem 1rem 1rem' }}>
                                  {run.error_msg && (
                                    <div className="state-message state-error"
                                      style={{ marginBottom: (run.outputs && Object.keys(run.outputs).length > 0) ? '1rem' : 0 }}>
                                      <strong>Error:</strong> {run.error_msg}
                                    </div>
                                  )}
                                  {run.outputs && Object.keys(run.outputs).length > 0 && <JsonBlock value={run.outputs} />}
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <Pager page={cur} pageCount={pageCount} total={runList.length} onPage={setPage} />
              </>
            );
          })()}
        </SectionCard>
      )}
    </div>
  );
}
