import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Search, CheckCircle, Circle, ChevronRight, Loader, Bell } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage } from './ui/UserUI';
import Modal from './Modal';
import NotificationPreferences from './NotificationPreferences';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function Services({ userId = 'user-001' }) {
  const navigate = useNavigate();
  const [services, setServices]           = useState([]);
  const [enrolledIds, setEnrolledIds]     = useState(new Set());
  const [loading, setLoading]             = useState(true);
  const [enrollingId, setEnrollingId]     = useState(null);
  const [unenrollingId, setUnenrollingId] = useState(null);
  const [searchQuery, setSearchQuery]     = useState('');
  const [error, setError]                 = useState(null);
  const [actionError, setActionError]     = useState(null);
  const [notifService, setNotifService]   = useState(null);   // enrolled service whose notification-settings modal is open

  useEffect(() => { loadAll(); }, [userId]);

  async function loadAll() {
    setLoading(true);
    setError(null);
    try {
      const [svcRes, enrollRes] = await Promise.all([
        fetch(`${API_BASE}/api/services`),
        fetch(`${API_BASE}/api/user/enrollments?user_id=${encodeURIComponent(userId)}`),
      ]);
      const svcData = await svcRes.json();
      const enrollData = await enrollRes.json();
      setServices(svcData.services || []);
      setEnrolledIds(new Set((enrollData.enrollments || []).map(e => e.service_id)));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleEnroll(svc) {
    setEnrollingId(svc.service_id);
    setActionError(null);
    try {
      const res = await fetch(`${API_BASE}/api/user/enroll`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, service_id: svc.service_id }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      setEnrolledIds(prev => new Set([...prev, svc.service_id]));
    } catch (err) {
      console.error('Enroll failed', err);
      setActionError(`Could not enroll in "${svc.name ?? svc.service_id}": ${err.message}`);
    } finally {
      setEnrollingId(null);
    }
  }

  async function handleUnenroll(service_id) {
    setUnenrollingId(service_id);
    setActionError(null);
    try {
      const res = await fetch(
        `${API_BASE}/api/user/enrollment?user_id=${encodeURIComponent(userId)}&service_id=${encodeURIComponent(service_id)}`,
        { method: 'DELETE' }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      setEnrolledIds(prev => {
        const next = new Set(prev);
        next.delete(service_id);
        return next;
      });
    } catch (err) {
      console.error('Unenroll failed', err);
      setActionError(`Could not unenroll: ${err.message}`);
    } finally {
      setUnenrollingId(null);
    }
  }

  const filtered = services.filter(s =>
    !searchQuery ||
    (s.name || '').toLowerCase().includes(searchQuery.toLowerCase()) ||
    (s.description || '').toLowerCase().includes(searchQuery.toLowerCase())
  );

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Services"
        subtitle="Browse available services and enroll to run them."
        actions={
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', background: 'var(--surface-light)', border: '1px solid var(--surface-border-light)', borderRadius: '8px', padding: '0.4rem 0.75rem' }}>
            <Search size={14} className="text-muted" />
            <input
              type="text"
              placeholder="Search services…"
              value={searchQuery}
              onChange={e => setSearchQuery(e.target.value)}
              style={{ background: 'transparent', border: 'none', outline: 'none', color: 'inherit', fontSize: '0.85rem', width: '180px' }}
            />
          </div>
        }
      />

      <SectionCard>
        {actionError && <StateMessage state="error" message={actionError} />}
        {loading && <StateMessage state="info" message="Loading services..." />}
        {!loading && error && <StateMessage state="error" message={`Could not load services: ${error}`} />}
        {!loading && !error && filtered.length === 0 && (
          <StateMessage state="info" message={searchQuery ? 'No services match your search.' : 'No services registered yet.'} />
        )}

        {!loading && filtered.length > 0 && (
          <div className="stack-sm">
            {filtered.map(svc => {
              const enrolled = enrolledIds.has(svc.service_id);
              const enrolling = enrollingId === svc.service_id;
              const unenrolling = unenrollingId === svc.service_id;
              const steps = svc.workflow_definition?.steps;
              const stepCount = steps ? Object.keys(steps).length : null;
              return (
                <div
                  key={svc.service_id}
                  className="glass-panel glass"
                  style={{ display: 'flex', alignItems: 'flex-start', gap: '1rem', padding: '1rem 1.25rem' }}
                >
                  {/* Status icon */}
                  <div style={{ paddingTop: '0.15rem', color: enrolled ? 'var(--primary-color)' : 'var(--border-strong)', flexShrink: 0 }}>
                    {enrolled ? <CheckCircle size={20} /> : <Circle size={20} />}
                  </div>

                  {/* Service info */}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: '1rem' }}>{svc.name ?? svc.service_id}</strong>
                      {svc.version_tag && (
                        <span className="text-muted" style={{ fontSize: '0.8rem' }}>v{svc.version_tag}</span>
                      )}
                      {enrolled && (
                        <span className="status-badge status-active" style={{ fontSize: '0.72rem' }}>enrolled</span>
                      )}
                    </div>
                    {svc.description && (
                      <p className="text-muted" style={{ margin: '0.3rem 0 0.4rem', fontSize: '0.84rem', lineHeight: 1.4 }}>
                        {svc.description}
                      </p>
                    )}
                    <div style={{ fontSize: '0.75rem', opacity: 0.6 }}>
                      {stepCount !== null
                        ? <span>{stepCount} step{stepCount !== 1 ? 's' : ''} (CWL workflow)</span>
                        : <span>single model</span>
                      }
                    </div>
                  </div>

                  {/* Actions */}
                  <div style={{ display: 'flex', gap: '0.5rem', flexShrink: 0, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    {enrolled && (
                      <button
                        className="btn btn-glass"
                        style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}
                        onClick={() => navigate(`/service/${svc.service_id}`)}
                      >
                        Open <ChevronRight size={14} />
                      </button>
                    )}
                    {enrolled && (
                      <button
                        className="btn btn-glass"
                        style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85rem' }}
                        onClick={() => setNotifService(svc)}
                        title="Notification settings"
                      >
                        <Bell size={14} /> Notifications
                      </button>
                    )}
                    <button
                      className="btn btn-glass"
                      disabled={enrolling}
                      style={{ fontSize: '0.85rem', minWidth: '80px' }}
                      onClick={() => handleEnroll(svc)}
                    >
                      {enrolling
                        ? <Loader size={13} style={{ animation: 'spin 1s linear infinite' }} />
                        : enrolled ? 'Update' : 'Enroll'}
                    </button>
                    {enrolled && (
                      <button
                        className="btn btn-glass"
                        disabled={unenrolling}
                        style={{ fontSize: '0.85rem', minWidth: '80px', color: 'var(--danger-color, #f87171)', borderColor: 'var(--danger-color, #f87171)' }}
                        onClick={() => handleUnenroll(svc.service_id)}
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

      <Modal
        isOpen={!!notifService}
        onClose={() => setNotifService(null)}
        title={`Notification settings${notifService ? ` — ${notifService.name ?? notifService.service_id}` : ''}`}
        size="sm"
      >
        {notifService && <NotificationPreferences userId={userId} serviceId={notifService.service_id} />}
      </Modal>
    </div>
  );
}
