import React, { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { PageHeader, StateMessage } from './ui/UserUI';
import DynamicDashboard from './dashboard/DynamicDashboard';
import { DashboardInteractionProvider } from './dashboard/DashboardInteractionContext';

const API_BASE = import.meta.env.VITE_API_URL ?? '';

const tabStyle = active => ({
  padding: '0.5rem 1.25rem',
  border: 'none',
  cursor: 'pointer',
  fontSize: '0.88rem',
  fontWeight: active ? 600 : 400,
  background: 'transparent',
  color: active ? 'var(--primary-color)' : 'var(--text-muted-light)',
  borderBottom: active ? '2px solid var(--primary-color)' : '2px solid transparent',
  transition: 'all 0.15s ease',
  borderRadius: '4px 4px 0 0',
});

export default function DynamicServicePage({ userId = 'user-001' }) {
  const { serviceId } = useParams();
  const [dashboards, setDashboards] = useState([]);
  const [initialRuns, setInitialRuns] = useState([]);
  const [modelId, setModelId]       = useState(null);
  const [activeTab, setActiveTab]   = useState(0);
  const [loading, setLoading]       = useState(true);
  const [error, setError]           = useState(null);

  useEffect(() => {
    if (!serviceId) return;
    setLoading(true);
    setError(null);
    Promise.all([
      fetch(`${API_BASE}/api/service/${serviceId}/dashboards`).then(r => r.json()),
      fetch(`${API_BASE}/api/user/runs?user_id=${encodeURIComponent(userId)}`).then(r => r.json()),
      fetch(`${API_BASE}/api/user/enrollments?user_id=${encodeURIComponent(userId)}`).then(r => r.json()),
    ])
      .then(([dashData, runData, enrollData]) => {
        setDashboards(dashData.dashboards ?? []);
        const enrollment = (enrollData.enrollments ?? []).find(e => e.service_id === serviceId);
        const modelName  = enrollment?.executable_id ?? null;
        const allRuns    = runData.runs ?? [];
        setModelId(modelName);
        setInitialRuns(modelName ? allRuns.filter(r => r.executable_id === modelName) : allRuns);
        setActiveTab(0);
        setLoading(false);
      })
      .catch(e => {
        setError(String(e));
        setLoading(false);
      });
  }, [serviceId, userId]);

  if (loading) return <StateMessage state="info" message="Loading dashboards…" />;
  if (error)   return <StateMessage state="error" message={error} />;
  if (!dashboards.length) return <StateMessage state="info" message="No dashboards configured for this service." />;

  const activeDashboard = dashboards[activeTab];

  return (
    <DashboardInteractionProvider
      key={serviceId}
      modelId={modelId}
      userId={userId}
      serviceId={serviceId}
      initialRuns={initialRuns}
    >
      <div className="animate-slide-in page-stack">
        <PageHeader
          title={activeDashboard.name}
          subtitle={`${dashboards.length} dashboard${dashboards.length !== 1 ? 's' : ''} · interactive`}
        />

        {dashboards.length > 1 && (
          <div style={{ display: 'flex', borderBottom: '1px solid var(--surface-border-light)', marginBottom: '0.5rem' }}>
            {dashboards.map((d, i) => (
              <button key={d.id} onClick={() => setActiveTab(i)} style={tabStyle(activeTab === i)}>
                {d.name}
              </button>
            ))}
          </div>
        )}

        <div style={{ marginBottom: '1.5rem' }}>
          <DynamicDashboard dashboardConfig={activeDashboard} />
        </div>
      </div>
    </DashboardInteractionProvider>
  );
}
