import React from 'react';

// Per-type configuration for the shared UploadModal. Each config describes the
// one upload type's validation, preview, endpoint, request body, result parsing
// and button labels. Validation/preview are lifted verbatim from the former
// inline forms on each management page.

export const ontologyUploadConfig = {
  title: 'Upload Ontology System',
  subtitle: 'One file registers one ontology system and version',
  fileLabel: 'ontology.json',
  hint: (
    <>
      Required fields: <code>ontology_id</code>, <code>version_tag</code>, <code>terms[]</code>.
      The file creates (or updates in place) one ontology system and version.
      An optional top-level <code>relations[]</code> array
      (<code>source_code</code>, <code>target_code</code>, <code>type</code>, optional <code>target_system</code>)
      populates the term graph.
    </>
  ),
  validate(json) {
    if (!json.ontology_id) throw new Error('Missing required field: ontology_id');
    if (!json.version_tag) throw new Error('Missing required field: version_tag');
    if (!Array.isArray(json.terms) || json.terms.length === 0) throw new Error('terms[] must be a non-empty array');
    if (json.relations !== undefined) {
      if (!Array.isArray(json.relations)) throw new Error('relations must be an array when present');
      json.relations.forEach((r, i) => {
        if (!r || !r.source_code || !r.target_code || !r.type)
          throw new Error(`relations[${i}] needs source_code, target_code and type`);
      });
    }
  },
  renderPreview(parsed) {
    return (
      <>
        <div>
          <strong>{parsed.ontology_id}</strong>
          <span className="text-muted" style={{ marginLeft: '0.5rem' }}>{parsed.version_tag}</span>
        </div>
        <div className="text-muted" style={{ marginTop: '0.2rem' }}>
          {parsed.terms.length} term{parsed.terms.length !== 1 ? 's' : ''}
          {Array.isArray(parsed.relations) && parsed.relations.length > 0 && (
            <span>&nbsp;·&nbsp;{parsed.relations.length} relation{parsed.relations.length !== 1 ? 's' : ''}</span>
          )}
          {parsed.description && <span>&nbsp;·&nbsp;{parsed.description.slice(0, 80)}{parsed.description.length > 80 ? '…' : ''}</span>}
        </div>
      </>
    );
  },
  endpoint: '/api/ontology/upload',
  buildBody: parsed => ({ ontology: parsed }),
  parseResult: (res, data) => ({
    status: res.ok && !data.error ? 'success' : 'error',
    result: data,
  }),
  labels: { submit: 'Upload Ontology System', busy: 'Uploading...', success: 'Uploaded' },
};

export const modelUploadConfig = {
  title: 'Register Executable',
  subtitle: 'Choose the manifest.json for your executable',
  fileLabel: 'manifest.json',
  hint: (
    <>
      <strong>Prerequisite:</strong> the <code>ontology_version_tag</code> in the manifest must already exist in the ontology registry.
    </>
  ),
  validate(json) {
    const imageUri = json.executable?.image_uri || json.image_uri;
    if (!json.executable_id || !json.version || !imageUri || !json.ontology_version_tag) {
      throw new Error('Missing required fields: executable_id, version, executable.image_uri (or image_uri), ontology_version_tag');
    }
    if (!Array.isArray(json.definitions) || json.definitions.length === 0) {
      throw new Error('definitions[] must be a non-empty array');
    }
  },
  renderPreview(parsed) {
    const ins = parsed.definitions?.filter(d => d.type === 'INPUT').length ?? 0;
    const outs = parsed.definitions?.filter(d => d.type === 'OUTPUT').length ?? 0;
    const imageUri = parsed.executable?.image_uri || parsed.image_uri;
    return (
      <>
        <div>
          <strong>{parsed.executable_id}</strong>
          <span className="text-muted" style={{ marginLeft: '0.5rem' }}>v{parsed.version}</span>
        </div>
        <div className="text-muted" style={{ marginTop: '0.2rem' }}>ontology: {parsed.ontology_version_tag}</div>
        <div className="text-muted">{ins} input{ins !== 1 ? 's' : ''}, {outs} output{outs !== 1 ? 's' : ''}</div>
        {imageUri && <code className="inline-code-soft" style={{ marginTop: '0.35rem', display: 'block' }}>{imageUri}</code>}
      </>
    );
  },
  endpoint: '/api/executable/upload',
  buildBody: parsed => ({ manifest: parsed }),
  parseResult: (res, data) => ({ status: res.ok ? 'success' : 'error', result: data }),
  settleMs: 1200,   // model registry lags the DB write; let it settle before reload
  labels: { submit: 'Register Executable', busy: 'Registering...', success: 'Registered' },
};

export const serviceUploadConfig = {
  title: 'Register Service',
  subtitle: 'Choose the service_manifest.json from your workflow directory',
  fileLabel: 'service_manifest.json',
  hint: (
    <>
      <strong>Note:</strong> all model steps referenced in <code>workflow_definition.steps</code> must already be registered as models.
    </>
  ),
  validate(json) {
    if (!json.service_id) throw new Error('Missing required field: service_id');
    if (!json.version) throw new Error('Missing required field: version');
    if (!json.workflow_definition || typeof json.workflow_definition !== 'object') {
      throw new Error('workflow_definition must be an object');
    }
    const steps = json.workflow_definition.steps || {};
    if (typeof steps !== 'object' || Object.keys(steps).length === 0) {
      throw new Error('workflow_definition.steps must be a non-empty object');
    }
  },
  renderPreview(parsed) {
    const stepNames = parsed.workflow_definition?.steps ? Object.keys(parsed.workflow_definition.steps) : [];
    return (
      <>
        <div>
          <strong>{parsed.service_id}</strong>
          <span className="text-muted" style={{ marginLeft: '0.5rem' }}>v{parsed.version}</span>
        </div>
        {parsed.description && (
          <div className="text-muted" style={{ marginTop: '0.2rem' }}>{parsed.description}</div>
        )}
        <div className="text-muted" style={{ marginTop: '0.2rem' }}>
          {stepNames.length} step{stepNames.length !== 1 ? 's' : ''}
          {stepNames.length > 0 && <span>&nbsp;·&nbsp;{stepNames.join(' → ')}</span>}
        </div>
      </>
    );
  },
  endpoint: '/api/service/upload',
  buildBody: parsed => ({ service_manifest: parsed }),
  // 409 = version already registered (versions are immutable); show the detail verbatim.
  parseResult: (res, data) => ({
    status: res.ok ? 'success' : 'error',
    result: res.ok ? data : { error: data.detail || data.error || `HTTP ${res.status}` },
  }),
  labels: { submit: 'Register Service', busy: 'Registering...', success: 'Registered' },
};

export const dashboardUploadConfig = {
  title: 'Upload Dashboard',
  subtitle: 'One file registers one dashboard (widgets + term bindings) for a service',
  fileLabel: 'dashboard.json',
  hint: (
    <>
      <strong>Prerequisites:</strong> the <code>service_id</code> must name a registered service, and every
      widget&apos;s <code>component_key</code> and bound <code>term_code</code>/<code>term_system</code>
      must already exist. Re-uploading a dashboard of the same name for the same service is a no-op
      (<code>already_exists</code>).
    </>
  ),
  validate(json) {
    if (!json.service_id) throw new Error('Missing required field: service_id (the service slug this dashboard belongs to)');
    if (!json.name) throw new Error('Missing required field: name');
    if (!Array.isArray(json.widgets) || json.widgets.length === 0) throw new Error('widgets[] must be a non-empty array');
    json.widgets.forEach((w, i) => {
      if (!w || !w.component_key) throw new Error(`widgets[${i}] needs a component_key`);
    });
  },
  renderPreview(parsed) {
    const kinds = [...new Set((parsed.widgets || []).map(w => w.component_key))];
    return (
      <>
        <div>
          <strong>{parsed.name}</strong>
          <span className="text-muted" style={{ marginLeft: '0.5rem' }}>{parsed.service_id}</span>
        </div>
        <div className="text-muted" style={{ marginTop: '0.2rem' }}>
          {parsed.widgets.length} widget{parsed.widgets.length !== 1 ? 's' : ''}
          {kinds.length > 0 && <span>&nbsp;·&nbsp;{kinds.join(', ')}</span>}
        </div>
      </>
    );
  },
  endpoint: '/api/dashboard/upload',
  buildBody: parsed => ({ dashboard: parsed }),
  parseResult: (res, data) => ({
    status: res.ok && !data.error ? 'success' : 'error',
    result: res.ok ? data : { error: data.detail || data.error || `HTTP ${res.status}` },
  }),
  labels: { submit: 'Upload Dashboard', busy: 'Uploading...', success: 'Uploaded' },
};
