import React from 'react';
import { PageHeader, SectionCard, StateMessage } from './ui/UserUI';
import { useApiLoad } from '../hooks/useApiLoad';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function Nudges({ userId = 'user-001' }) {
  const { data: nudges, loading, error } = useApiLoad(
    () => fetch(`${API_BASE}/api/user/nudges?user_id=${encodeURIComponent(userId)}&limit=50`)
      .then(r => r.json()).then(d => d.nudges || []),
    [userId],
    [],
  );

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader title="Notifications" subtitle="Health nudges and action recommendations." />

      <SectionCard title="Nudge History">
        {loading && <StateMessage state="info" message="Loading notifications..." />}
        {!loading && error && <StateMessage state="error" message={`Failed to load: ${error}`} />}
        {!loading && !error && nudges.length === 0 && (
          <StateMessage state="info" message="No notifications yet." />
        )}
        {!loading && !error && nudges.length > 0 && (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.85rem' }}>
              <thead>
                <tr style={{ borderBottom: '1px solid var(--surface-border-light)', opacity: 0.6 }}>
                  <th style={{ textAlign: 'left', padding: '0.4rem 0.75rem' }}>Time</th>
                  <th style={{ textAlign: 'left', padding: '0.4rem 0.75rem' }}>Action ID</th>
                  <th style={{ textAlign: 'left', padding: '0.4rem 0.75rem' }}>Message</th>
                </tr>
              </thead>
              <tbody>
                {nudges.map((n, i) => (
                  <tr key={n.id || i} style={{ borderBottom: '1px solid var(--surface-border-light)' }}>
                    <td style={{ padding: '0.5rem 0.75rem', opacity: 0.7, whiteSpace: 'nowrap' }}>
                      {n.sent_at ? new Date(n.sent_at).toLocaleString() : '—'}
                    </td>
                    <td style={{ padding: '0.5rem 0.75rem' }}>
                      <code style={{ fontSize: '0.8rem' }}>{n.action_id || '—'}</code>
                    </td>
                    <td style={{ padding: '0.5rem 0.75rem', opacity: 0.85 }}>{n.message || '—'}</td>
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
