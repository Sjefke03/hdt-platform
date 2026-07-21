import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Plus, Pencil, Upload } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';
import UploadModal from './UploadModal';
import { serviceUploadConfig } from './uploadConfigs';

const API_BASE = import.meta.env.VITE_API_URL || '';

export default function ServiceManagement() {
  const [uploadOpen, setUploadOpen] = useState(false);

  const [services, setServices] = useState([]);
  const [servicesError, setServicesError] = useState('');
  const [loadingServices, setLoadingServices] = useState(false);

  async function loadServices() {
    setLoadingServices(true);
    setServicesError('');
    try {
      const res = await fetch(`${API_BASE}/api/service/list`);
      const data = await res.json();
      setServices(Array.isArray(data.services) ? data.services : (Array.isArray(data) ? data : []));
    } catch (err) {
      setServicesError(err.message || 'Unable to load services');
    } finally {
      setLoadingServices(false);
    }
  }

  useEffect(() => { loadServices(); }, []);

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Service Management"
        subtitle="Register CWL workflow services and review the service registry"
        actions={(
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button className="btn btn-primary" onClick={() => setUploadOpen(true)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Upload size={16} /> Register Service
            </button>
            <Link to="/services/new" className="btn btn-glass" style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Plus size={16} /> New Service
            </Link>
            <ReloadButton onClick={loadServices} loading={loadingServices}>
              Reload Services
            </ReloadButton>
          </div>
        )}
      />

      <UploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        config={serviceUploadConfig}
        onSuccess={loadServices}
      />

      <SectionCard title="Registered Services" subtitle="Active CWL workflow services in the registry">
        {loadingServices && <StateMessage state="info" message="Loading services..." />}
        {!loadingServices && servicesError && <StateMessage state="error" message={servicesError} />}
        {!loadingServices && !servicesError && services.length === 0 && (
          <StateMessage state="info" message="No services registered yet." />
        )}
        {!loadingServices && !servicesError && services.length > 0 && (
          <div className="flex-stack-sm">
            {services.map((svc, index) => {
              const steps = svc.workflow_definition?.steps || {};
              const stepCount = typeof steps === 'object' ? Object.keys(steps).length : 0;
              const stepNames = typeof steps === 'object' ? Object.keys(steps) : [];
              return (
                <div key={`${svc.service_id || 'svc'}-${index}`} className="list-item-card hover-lift">
                  <div className="list-item-head">
                    <div className="flex-row" style={{ gap: '0.5rem' }}>
                      <strong>{svc.name}</strong>
                      <span className="text-muted" style={{ fontSize: '0.85rem' }}>v{svc.version_tag || 'n/a'}</span>
                    </div>
                    <div className="flex-row" style={{ gap: '0.5rem', alignItems: 'center' }}>
                      <Link
                        to={`/services/${encodeURIComponent(svc.name)}/edit`}
                        className="btn btn-glass"
                        style={{ display: 'inline-flex', alignItems: 'center', gap: '0.25rem', padding: '0.2rem 0.55rem', fontSize: '0.78rem' }}
                      >
                        <Pencil size={13} /> Edit
                      </Link>
                      <span className="status-badge status-active">stored</span>
                    </div>
                  </div>
                  {svc.description && (
                    <p className="text-muted" style={{ margin: '0.15rem 0 0', fontSize: '0.82rem' }}>{svc.description}</p>
                  )}
                  <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
                    {stepCount} step{stepCount !== 1 ? 's' : ''}
                    {stepNames.length > 0 && (
                      <span className="text-muted">&nbsp;·&nbsp;{stepNames.join(' → ')}</span>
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
