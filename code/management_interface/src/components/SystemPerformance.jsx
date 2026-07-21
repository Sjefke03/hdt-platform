import React, { useState, useEffect, useRef } from 'react';
import { Server, Cpu, Gauge, Workflow, Layers, Timer, Clock } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, StatCard, Pager, paginate } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';

const API_BASE = import.meta.env.VITE_API_URL || '';
const REFRESH_MS = 5000;   // live dashboard — poll the DB-derived snapshot

// ── formatting helpers ────────────────────────────────────────────────────────
const fmtMs = (ms) =>
  ms == null ? '—' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`;
const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString() : '—');
const fmtAge = (s) =>
  s == null ? '—' : s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;

// liveness badge: stale (no recent heartbeat) → error; else colour by reported status
const instClass = (inst) =>
  !inst.active ? 'status-error'
    : inst.status === 'ACTIVE' ? 'status-active'
    : inst.status === 'IDLE' ? 'status-warning'
    : 'status-ok';
const instLabel = (inst) => (!inst.active ? 'stale' : (inst.status || '').toLowerCase() || 'live');

function InstanceTable({ block, page, onPage, idHeader }) {
  const items = block?.instances || [];
  if (items.length === 0) {
    return <StateMessage state="info" message="No instances have checked in yet." />;
  }
  const { rows, pageCount, page: cur } = paginate(items, page);
  return (
    <>
      <div className="table-container">
        <table>
          <thead>
            <tr>{[idHeader, 'Status', 'Last heartbeat', 'Seen'].map(h => <th key={h}>{h}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map(inst => (
              <tr key={inst.id} className="hover-lift">
                <td style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}>{inst.id}</td>
                <td><span className={`status-badge ${instClass(inst)}`}>{instLabel(inst)}</span></td>
                <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtDate(inst.last_heartbeat)}</td>
                <td className="text-muted" style={{ fontSize: '0.85rem' }}>{fmtAge(inst.age_s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager page={cur} pageCount={pageCount} total={items.length} onPage={onPage} />
    </>
  );
}

export default function SystemPerformance() {
  const [stats, setStats] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [tier, setTier] = useState('orchestrators');   // instances sub-selector
  const [instPage, setInstPage] = useState(1);
  const timer = useRef(null);

  async function load() {
    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/system-performance`);
      const json = await res.json().catch(() => ({}));
      if (json.stats) {
        setStats(json.stats);
        setError('');
      } else {
        setError(json.error === 'timeout'
          ? 'System metrics timed out — is the management data manager running?'
          : 'System metrics were unavailable.');
      }
    } catch (err) {
      setError(err.message || 'Unable to load system performance');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    timer.current = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer.current);
  }, []);

  const orch = stats?.instances?.orchestrators;
  const runners = stats?.instances?.runners;
  const wf = stats?.workflows;
  const queue = stats?.queue;
  const loadingFirst = stats === null;

  // A dispatched run is EITHER executing on a runner OR queued; at most (alive runners) execute
  // at once. The backend splits in_flight_runs into executing/queued — the real throughput
  // throttle is the runner count (the orchestrator dispatches freely).
  const runnersAlive = runners?.active ?? 0;
  const executing = queue?.executing ?? 0;
  const queued = queue?.queued ?? 0;
  const utilPct = runnersAlive ? Math.round((100 * executing) / runnersAlive) : 0;

  const TIERS = [
    { key: 'orchestrators', label: 'Orchestrators', count: orch?.registered ?? 0 },
    { key: 'runners', label: 'Executable Runners', count: runners?.registered ?? 0 },
  ];

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="System Performance"
        subtitle="Live orchestration — instance liveness, runner utilization, services in flight, queue backlog, and queue→finish timing"
        actions={<ReloadButton onClick={load} loading={loading}>Refresh</ReloadButton>}
      />

      {error && <StateMessage state={stats ? 'warning' : 'error'} message={error} />}

      {/* ── overview cards ──────────────────────────────────────────────── */}
      <div className="grid-cards">
        <StatCard icon={<Server color="var(--primary-color)" size={30} />} label="Orchestrators"
          value={orch ? `${orch.active} / ${orch.registered}` : '—'} sub="active / registered" />
        <StatCard icon={<Cpu color="#1abc9c" size={30} />} label="Executable Runners"
          value={runners ? `${runners.active} / ${runners.registered}` : '—'} sub="active / registered" />
        <StatCard icon={<Gauge color="#e74c3c" size={30} />} label="Runner Utilization"
          value={runners ? `${executing} / ${runnersAlive}` : '—'}
          sub={runners ? `${utilPct}% busy · ${Math.max(runnersAlive - executing, 0)} free` : 'Loading…'} />
        <StatCard icon={<Workflow color="#9b59b6" size={30} />} label="Services in flight"
          value={wf ? wf.in_flight : '—'} sub={wf ? `workflows in progress · ${wf.total} total` : 'Loading…'} />
        <StatCard icon={<Layers color="#e67e22" size={30} />} label="Queued"
          value={queue ? queued : '—'} sub={queue ? `dispatched, waiting for a free runner · ${executing} executing` : 'Loading…'} />
        <StatCard icon={<Timer color="#f1c40f" size={30} />} label="Avg queue time"
          value={queue ? fmtMs(queue.queue_wait_ms?.avg) : '—'}
          sub={queue ? `across all containers · n=${queue.queue_wait_ms?.n ?? 0}` : 'Loading…'} />
        <StatCard icon={<Clock color="#2ecc71" size={30} />} label="Avg end-to-end"
          value={wf ? fmtMs(wf.latency_ms?.avg) : '—'}
          sub={wf ? `per completed service · max ${fmtMs(wf.latency_ms?.max)}` : 'Loading…'} />
      </div>

      {/* ── instances ───────────────────────────────────────────────────── */}
      <SectionCard
        title="Instances"
        subtitle="Registered = checked in recently · active = heartbeat within the freshness window (DB heartbeat, broker-independent)"
      >
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: '1rem' }}>
          {TIERS.map(t => (
            <button
              key={t.key}
              className={`btn ${tier === t.key ? 'btn-primary' : 'btn-glass'}`}
              onClick={() => { setTier(t.key); setInstPage(1); }}
            >
              {t.label}{!loadingFirst ? ` (${t.count})` : ''}
            </button>
          ))}
        </div>
        {loadingFirst ? (
          <StateMessage state="info" message="Loading instances…" />
        ) : tier === 'orchestrators' ? (
          <InstanceTable block={orch} page={instPage} onPage={setInstPage} idHeader="Orchestrator instance" />
        ) : (
          <InstanceTable block={runners} page={instPage} onPage={setInstPage} idHeader="Runner instance" />
        )}
      </SectionCard>
    </div>
  );
}
