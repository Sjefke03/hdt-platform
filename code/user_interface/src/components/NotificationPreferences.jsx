import React, { useEffect, useState } from 'react';
import { StateMessage } from './ui/UserUI';

const API_BASE = import.meta.env.VITE_API_URL ?? '';

// Notification preferences: this service's notifiables with the user's effective opt-in
// flag. Rendered inside the service page's "Notification settings" modal — scoped to the
// service via `serviceId`, so only that service's nudges are shown.
export default function NotificationPreferences({ userId = 'user-001', serviceId }) {
  const [notifiables, setNotifiables] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(null);

  useEffect(() => { loadNotifiables(); }, [userId, serviceId]);

  async function loadNotifiables() {
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams({ user_id: userId });
      if (serviceId) params.set('service_id', serviceId);
      const res = await fetch(`${API_BASE}/api/user/notifiables?${params.toString()}`);
      const data = await res.json();
      setNotifiables(data.notifiables || []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleToggle(notifiableId, currentEnabled) {
    setSaving(notifiableId);
    // Optimistic flip; reconcile from the server response.
    setNotifiables(prev => prev.map(n => n.id === notifiableId ? { ...n, enabled: !currentEnabled } : n));
    try {
      const res = await fetch(`${API_BASE}/api/user/notifiable`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, notifiable_id: notifiableId, enabled: !currentEnabled }),
      });
      const data = await res.json();
      if (data.status !== 'ok') {
        // Revert on failure.
        setNotifiables(prev => prev.map(n => n.id === notifiableId ? { ...n, enabled: currentEnabled } : n));
        setError(data.error || 'Update failed.');
      }
    } catch (err) {
      setNotifiables(prev => prev.map(n => n.id === notifiableId ? { ...n, enabled: currentEnabled } : n));
      setError(err.message);
    } finally {
      setSaving(null);
    }
  }

  if (loading) return <StateMessage state="info" message="Loading preferences…" />;
  if (error)   return <StateMessage state="error" message={`Failed: ${error}`} />;
  if (!notifiables.length) return <StateMessage state="info" message="No notifications are configured yet." />;

  return (
    <div style={{ width: '100%', display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
      <p style={{ fontSize: '0.85rem', opacity: 0.7, marginTop: 0 }}>
        Choose which health nudges you want to receive when a model run finishes.
      </p>
      {notifiables.map(n => (
        <label
          key={n.id}
          style={{
            display: 'flex', alignItems: 'center', gap: '1rem', padding: '0.85rem 1rem',
            borderRadius: 'var(--radius-md, 8px)', border: '1px solid var(--surface-border-light)',
            cursor: saving === n.id ? 'wait' : 'pointer',
          }}
        >
          <input
            type="checkbox"
            checked={!!n.enabled}
            onChange={() => handleToggle(n.id, n.enabled)}
            disabled={saving === n.id}
            style={{ cursor: 'inherit', width: '18px', height: '18px' }}
          />
          <div style={{ flex: 1 }}>
            <div style={{ fontWeight: 500 }}>{n.label || n.term_code}</div>
            {n.message && <div style={{ fontSize: '0.82rem', opacity: 0.7 }}>{n.message}</div>}
          </div>
          <code style={{ fontSize: '0.72rem', opacity: 0.5 }}>{n.term_code}</code>
        </label>
      ))}
    </div>
  );
}
