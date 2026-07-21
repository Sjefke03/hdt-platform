import React, { useEffect, useState } from 'react';
import { Upload } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage } from './ui/AdminUI';
import ReloadButton from './ui/ReloadButton';
import UploadModal from './UploadModal';
import { modelUploadConfig } from './uploadConfigs';

const API_BASE = import.meta.env.VITE_API_URL || '';

const BADGE_DANGER = {
  display: 'inline-flex', alignItems: 'center', gap: '0.3rem',
  padding: '0.2rem 0.55rem', borderRadius: '999px', fontSize: '0.72rem', fontWeight: 600,
  background: 'rgba(220, 53, 69, 0.12)', color: 'var(--danger-color)',
};
const CARD_DANGER = { borderColor: 'var(--danger-color)' };

export default function ExecutableManagement() {
  const [uploadOpen, setUploadOpen] = useState(false);

  const [models, setModels] = useState([]);
  const [modelsError, setModelsError] = useState('');
  const [loadingExecutables, setLoadingModels] = useState(false);

  // executable_id → { in_registry, registry_tag }
  const [registryMap, setRegistryMap] = useState({});
  const [orphans, setOrphans] = useState([]);
  const [registryError, setRegistryError] = useState('');

  async function loadModels() {
    setLoadingModels(true);
    setModelsError('');
    try {
      await fetch(`${API_BASE}/api/executable/request`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      await new Promise(r => setTimeout(r, 600));
      const res = await fetch(`${API_BASE}/api/responses`);
      const data = await res.json();
      const modelResponse = data.find(r => r.queue === 'management.executable.response');
      setModels(Array.isArray(modelResponse?.payload?.executables) ? modelResponse.payload.executables : []);
    } catch (err) {
      setModelsError(err.message || 'Unable to load executables');
    } finally {
      setLoadingModels(false);
    }
  }

  async function loadRegistryStatus() {
    setRegistryError('');
    try {
      const res = await fetch(`${API_BASE}/api/executable/registry-status`);
      if (!res.ok) { setRegistryError(`Registry check failed (HTTP ${res.status})`); return; }
      const data = await res.json();
      if (data.registry_error) { setRegistryError(data.registry_error); return; }
      const map = {};
      for (const m of (data.executables_with_status || [])) {
        map[m.executable_id] = { in_registry: m.in_registry, registry_tag: m.registry_tag };
      }
      setRegistryMap(map);
      setOrphans(data.orphans || []);
    } catch (err) {
      setRegistryError(err.message || 'Registry status unavailable');
    }
  }

  async function loadAll() {
    await Promise.all([loadModels(), loadRegistryStatus()]);
  }

  useEffect(() => { loadAll(); }, []);

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title="Executable Management"
        subtitle="Register executable manifests and review the executable registry"
        actions={(
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button className="btn btn-primary" onClick={() => setUploadOpen(true)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Upload size={16} /> Register Executable
            </button>
            <ReloadButton onClick={loadAll} loading={loadingExecutables}>
              Reload Executables
            </ReloadButton>
          </div>
        )}
      />

      <UploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        config={modelUploadConfig}
        onSuccess={loadAll}
      />

      <SectionCard
        title="Registered Executables"
        subtitle="Executables in the database — red border indicates image missing from container registry"
      >
        {loadingExecutables && <StateMessage state="info" message="Loading executables..." />}
        {!loadingExecutables && modelsError && <StateMessage state="error" message={modelsError} />}
        {!loadingExecutables && registryError && (
          <StateMessage state="warning" message={`Registry check: ${registryError}`} />
        )}
        {!loadingExecutables && !modelsError && models.length === 0 && (
          <StateMessage state="info" message="No executables registered yet." />
        )}
        {!loadingExecutables && !modelsError && models.length > 0 && (
          <div className="flex-stack-sm">
            {models.map((model, index) => {
              const ins  = (model.definitions || []).filter(d => d.type === 'INPUT').length;
              const outs = (model.definitions || []).filter(d => d.type === 'OUTPUT').length;
              const reg  = registryMap[model.executable_id];
              const inRegistry = reg?.in_registry;
              const checked = reg !== undefined;
              return (
                <div
                  key={`${model.executable_id || 'model'}-${index}`}
                  className="list-item-card hover-lift"
                  style={checked && !inRegistry ? CARD_DANGER : {}}
                >
                  <div className="list-item-head">
                    <div className="flex-row" style={{ gap: '0.5rem' }}>
                      <strong>{model.executable_id}</strong>
                      <span className="text-muted" style={{ fontSize: '0.85rem' }}>v{model.version || 'n/a'}</span>
                    </div>
                    <div className="flex-row" style={{ gap: '0.4rem' }}>
                      <span className="status-badge status-active">stored</span>
                      {checked && inRegistry  && <span className="status-badge status-active">in registry</span>}
                      {checked && !inRegistry && <span style={BADGE_DANGER}>missing from registry</span>}
                    </div>
                  </div>
                  {model.image_uri && <code className="inline-code-soft">{model.image_uri}</code>}
                  <div style={{ fontSize: '0.78rem', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
                    {model.ontology_version_tag && <span>ontology: {model.ontology_version_tag}&nbsp;·&nbsp;</span>}
                    {ins} input{ins !== 1 ? 's' : ''}, {outs} output{outs !== 1 ? 's' : ''}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {!loadingExecutables && orphans.length > 0 && (
          <div style={{ marginTop: '1.25rem' }}>
            <p style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--warning-color)', marginBottom: '0.5rem' }}>
              Images in registry not registered in database ({orphans.length})
            </p>
            <div className="flex-stack-sm">
              {orphans.map(name => (
                <div key={name} className="list-item-card" style={{ borderColor: 'var(--warning-color)' }}>
                  <div className="list-item-head">
                    <code className="inline-code-soft">{name}</code>
                    <span className="status-badge status-warning">orphan</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </SectionCard>
    </div>
  );
}
