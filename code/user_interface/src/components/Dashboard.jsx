import React, { useState, useEffect } from 'react';
import { Target, Activity as ActivityIcon, Info, HeartPulse, ShieldCheck, AlertTriangle, FlaskConical, Clock, CheckCircle2, XCircle, Loader2 } from 'lucide-react';
import HumanMetabolismAvatar from './HumanMetabolismAvatar';
import { SectionCard } from './ui/UserUI';

const API_BASE = import.meta.env.VITE_API_URL || '';

const SimpleSummary = ({ title, status, icon, type = 'info' }) => {
  const bgColor = type === 'danger' ? 'var(--danger-bg)' : type === 'warning' ? 'var(--warn-bg)' : 'var(--surface-2)';
  const textColor = type === 'danger' ? 'var(--danger)' : type === 'warning' ? 'var(--warn)' : 'var(--fg-muted)';
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', padding: '1rem', background: bgColor, borderRadius: 'var(--radius-md)' }}>
      {icon}
      <div>
        <h4 style={{ margin: 0, fontSize: '1rem' }}>{title}</h4>
        <span style={{ color: textColor, fontSize: '0.85rem' }}>{status}</span>
      </div>
    </div>
  );
};

function StatCard({ value, label, icon }) {
  return (
    <div className="glass" style={{ padding: '1.25rem 1.5rem', display: 'flex', alignItems: 'center', gap: '1rem', flex: 1, minWidth: 0 }}>
      <div style={{ width: 40, height: 40, borderRadius: 'var(--radius-md)', background: 'var(--accent-bg)', color: 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
        {icon}
      </div>
      <div style={{ minWidth: 0 }}>
        <p style={{ margin: 0, fontSize: '1.5rem', fontWeight: 700, color: 'var(--fg)', lineHeight: 1.1 }}>{value}</p>
        <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--fg-muted)', marginTop: '0.2rem' }}>{label}</p>
      </div>
    </div>
  );
}

function RunRow({ run }) {
  const date = run.run_at ? new Date(run.run_at) : null;
  const timeAgo = date ? formatRelative(date) : '—';
  const statusIcon = run.status === 'COMPLETED'
    ? <CheckCircle2 size={16} color="var(--ok)" />
    : run.status === 'FAILED'
    ? <XCircle size={16} color="var(--danger)" />
    : <Loader2 size={16} color="var(--warn)" />;

  const serviceName = run.executable_id || 'Unknown service';

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', padding: '0.75rem 0', borderBottom: '1px solid var(--border)' }}>
      <div style={{ flexShrink: 0 }}>{statusIcon}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <p style={{ margin: 0, fontSize: '0.9rem', fontWeight: 500, color: 'var(--fg)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{serviceName}</p>
        <p style={{ margin: 0, fontSize: '0.78rem', color: 'var(--fg-muted)' }}>{date ? date.toLocaleString() : '—'}</p>
      </div>
      <span style={{ fontSize: '0.78rem', color: 'var(--fg-muted)', whiteSpace: 'nowrap' }}>{timeAgo}</span>
    </div>
  );
}

function formatRelative(date) {
  const diffMs = Date.now() - date.getTime();
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

export default function Dashboard({ userId = 'user-001' }) {
  const [runs, setRuns] = useState([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    async function load() {
      try {
        const res = await fetch(`${API_BASE}/api/user/runs?user_id=${encodeURIComponent(userId)}&limit=10`);
        if (res.ok) {
          const data = await res.json();
          setRuns(data.runs || []);
        }
      } catch (err) {
        console.error("Failed to load runs", err);
      } finally {
        setLoading(false);
      }
    }
    load();
  }, [userId]);

  const latestRun = runs[0] || null;
  const completedRuns = runs.filter(r => r.status === 'COMPLETED');
  const diagnoses = latestRun?.outputs?.diagnoses || [];
  const hasDiagnoses = diagnoses.length > 0;

  const highestSeverity = hasDiagnoses
    ? (diagnoses.some(d => d.severity === 'high') ? 'high' : diagnoses.some(d => d.severity === 'medium') ? 'medium' : 'low')
    : 'optimal';
  const overallStatus = highestSeverity === 'high' ? 'Critical Attention Required' : highestSeverity === 'medium' ? 'Elevated Risks Detected' : 'Optimal';
  const statusColor = highestSeverity === 'high' ? 'var(--danger)' : highestSeverity === 'medium' ? 'var(--warn)' : 'var(--accent)';

  const summaryCards = hasDiagnoses ? diagnoses.slice(0, 3).map((d, i) => (
    <SimpleSummary
      key={i}
      icon={d.severity === 'high' ? <AlertTriangle color="var(--danger)" size={24} /> : d.severity === 'medium' ? <Info color="var(--warn)" size={24} /> : <HeartPulse color="var(--accent)" size={24} />}
      title={d.condition || d.name || 'Diagnosis'}
      status={d.probability > 0 ? `${(d.probability * 100).toFixed(0)}% probability` : 'Detected'}
      type={d.severity === 'high' ? 'danger' : d.severity === 'medium' ? 'warning' : 'info'}
    />
  )) : (
    <>
      <SimpleSummary icon={<HeartPulse color="var(--accent)" size={24} />} title="Cardiovascular" status="In healthy range" />
      <SimpleSummary icon={<Target color="var(--accent)" size={24} />} title="Adherence Target" status="On track today" />
      <SimpleSummary icon={<ActivityIcon color="var(--accent)" size={24} />} title="Activity Level" status="Stable baseline" />
    </>
  );

  const lastRunDate = latestRun?.run_at ? new Date(latestRun.run_at) : null;
  const daysSinceLast = lastRunDate ? Math.floor((Date.now() - lastRunDate.getTime()) / 86400000) : null;

  const uniqueServices = [...new Set(completedRuns.map(r => r.executable_id).filter(Boolean))].length;

  const panelBodyStyle = { flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' };
  const avatarPanelBodyStyle = { ...panelBodyStyle, alignItems: 'stretch', justifyContent: 'center' };

  return (
    <div className="animate-fade-in" style={{ display: 'flex', flexDirection: 'column', gap: '2rem' }}>
      <header>
        <h1 className="text-gradient" style={{ marginBottom: '0.5rem' }}>Your Health Summary</h1>
        <p className="text-muted" style={{ maxWidth: '600px', fontSize: '1.1rem' }}>
          {highestSeverity === 'optimal' ? 'Everything looks stable.' : 'Review your latest insights below.'} A clear overview of your digital twin status.
        </p>
      </header>

      {/* Stat strip */}
      <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap' }}>
        <StatCard
          value={loading ? '…' : completedRuns.length}
          label="Assessments completed"
          icon={<FlaskConical size={20} />}
        />
        <StatCard
          value={loading ? '…' : uniqueServices || '—'}
          label="Services used"
          icon={<ActivityIcon size={20} />}
        />
        <StatCard
          value={loading ? '…' : daysSinceLast === null ? 'Never' : daysSinceLast === 0 ? 'Today' : `${daysSinceLast}d ago`}
          label="Last assessment"
          icon={<Clock size={20} />}
        />
      </div>

      {/* Status + Avatar */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(350px, 1fr))', gap: '1.5rem' }}>
        <SectionCard
          title={(
            <span style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', color: statusColor }}>
              {highestSeverity !== 'optimal' && highestSeverity !== 'low' ? <AlertTriangle size={24} /> : <ShieldCheck size={24} />}
              Current Status: {loading ? 'Loading…' : overallStatus}
            </span>
          )}
          className="dashboard-card"
          bodyStyle={panelBodyStyle}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem', flex: 1 }}>
            {summaryCards}
          </div>
        </SectionCard>

        <SectionCard
          title="Digital Twin Avatar"
          subtitle="Analyzed health states mapped to your anatomy."
          className="dashboard-card"
          bodyStyle={avatarPanelBodyStyle}
        >
          <div style={{ flex: 1, width: '100%', minHeight: 0, display: 'flex', justifyContent: 'center', alignItems: 'stretch', position: 'relative' }}>
            <HumanMetabolismAvatar riskLevel={highestSeverity} diagnoses={diagnoses} />
          </div>
        </SectionCard>
      </div>

      {/* Recent assessments */}
      <SectionCard
        title="Recent Assessments"
        subtitle="Your latest simulation runs."
        className="dashboard-card"
      >
        {loading ? (
          <p className="text-muted" style={{ margin: 0 }}>Loading…</p>
        ) : runs.length === 0 ? (
          <p className="text-muted" style={{ margin: 0 }}>No assessments yet. Run a service to get started.</p>
        ) : (
          <div>
            {runs.slice(0, 5).map((run, i) => (
              <RunRow key={run.run_id || i} run={run} />
            ))}
          </div>
        )}
      </SectionCard>
    </div>
  );
}
