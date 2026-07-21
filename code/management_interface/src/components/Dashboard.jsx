import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Activity, Users, Workflow, Package, BookOpen } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, StatCard } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function Dashboard() {
  const [stats, setStats] = useState(null);
  const [runs, setRuns] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  async function load() {
    setLoading(true);
    setError('');
    try {
      const [statsRes, runsRes] = await Promise.all([
        fetch(`${API_BASE}/api/stats`),
        fetch(`${API_BASE}/api/executable-runs`),
      ]);
      const statsData = await statsRes.json();
      const runsData = await runsRes.json();
      if (!statsData.stats) {
        throw new Error(statsData.error === 'timeout'
          ? 'Stats request timed out — is the management data manager running?'
          : 'Stats response was empty');
      }
      setStats(statsData.stats);
      setRuns(runsData.runs || []);
    } catch (err) {
      setError(err.message || 'Unable to load platform stats');
      setStats(null);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { load(); }, []);

  const mr = stats?.executable_runs;
  const dash = (v) => (v ?? v === 0 ? v : '—');
  const completed = mr?.by_status?.COMPLETED ?? 0;
  const failed = mr?.by_status?.FAILED ?? 0;

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Platform Overview"
        subtitle="Live snapshot of executable runs, users, and the ontology catalog"
        actions={<ReloadButton onClick={load} loading={loading}>Refresh</ReloadButton>}
      />

      {error && <StateMessage state="error" message={error} />}

      <div className="grid-cards">
        <StatCard
          icon={<Activity color="var(--primary-color)" size={32} />}
          label="Executable Runs"
          value={stats ? dash(mr?.total) : '—'}
          sub={stats ? `${completed} completed · ${failed} failed` : 'Loading…'}
        />
        <StatCard
          icon={<Users color="#2ecc71" size={32} />}
          label="Active Users"
          value={stats ? dash(stats.active_users) : '—'}
          sub={stats ? `of ${dash(stats.total_users)} registered` : 'Loading…'}
        />
        <StatCard
          icon={<Workflow color="#1abc9c" size={32} />}
          label="Services"
          value={stats ? dash(stats.services) : '—'}
          sub="available workflows"
        />
        <StatCard
          icon={<Package color="#f1c40f" size={32} />}
          label="Executables"
          value={stats ? dash(stats.executables) : '—'}
          sub="registered executables"
        />
        <StatCard
          icon={<BookOpen color="#9b59b6" size={32} />}
          label="Ontology"
          value={stats ? dash(stats.ontology_systems) : '—'}
          sub={stats ? `${dash(stats.terms)} terms · ${dash(stats.relations)} relations` : 'Loading…'}
        />
      </div>

      <SectionCard
        title="Recent Executable Runs"
        subtitle="Latest executions across the platform"
        actions={<Link className="btn btn-glass" to="/executable-runs">View all</Link>}
      >
        {runs === null ? (
          <StateMessage state="info" message="Loading recent runs..." />
        ) : runs.length === 0 ? (
          <StateMessage state="info" message="No executable runs recorded yet." />
        ) : (
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  {['Executable', 'Status', 'Exec (ms)', 'Run At'].map(h => <th key={h}>{h}</th>)}
                </tr>
              </thead>
              <tbody>
                {runs.slice(0, 8).map(run => (
                  <tr key={run.run_id} className="hover-lift">
                    <td>{run.executable_id}</td>
                    <td>
                      <span className={`status-badge ${run.status === 'COMPLETED' ? 'status-active' : 'status-warning'}`}>
                        {run.status}
                      </span>
                    </td>
                    <td>{run.execution_ms ?? '—'}</td>
                    <td className="text-muted" style={{ fontSize: '0.85rem' }}>
                      {run.run_at ? new Date(run.run_at).toLocaleString() : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>
    </div>
  );
}
