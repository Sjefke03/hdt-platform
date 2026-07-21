import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { applyNodeChanges, applyEdgeChanges } from '@xyflow/react';
import { ArrowLeft } from 'lucide-react';
import { PageHeader, SectionCard, StateMessage, Modal } from '../ui/AdminUI';
import EditorCanvas from './EditorCanvas';
import PropertyPanel from './PropertyPanel';
import JsonPreview from './JsonPreview';
import Toolbar from './Toolbar';
import { cwlToFlow, nextId } from './lib/cwlToFlow';
import { flowToCwl } from './lib/flowToCwl';
import { buildPanelIndex } from './lib/panels';
import { layoutNodes } from './lib/layout';
import { validateWorkflow } from './lib/validate';
import { bump, parseSemver } from './lib/semver';
import { deriveExecutableIO, uniq } from './lib/executableIO';
import { autoWire } from './lib/autoWire';

const API_BASE = import.meta.env.VITE_API_URL || '';

const EMPTY_META = {
  service_id: '', name: '', description: '', ontology_version_tag: '',
  baseVersion: '', passthrough: { class: 'Workflow', cwlVersion: 'HDT-CWL-1.1' },
};


export default function ServiceEditor() {
  const { serviceSlug } = useParams();
  const isNew = !serviceSlug;
  const navigate = useNavigate();

  const [meta, setMeta] = useState(EMPTY_META);
  const [nodes, setNodes] = useState([]);
  const [edges, setEdges] = useState([]);
  const [executables, setExecutables] = useState([]);
  const [panels, setPanels] = useState([]);
  const [ontologyTerms, setOntologyTerms] = useState([]);
  const [panelIndex, setPanelIndex] = useState({});
  const [selection, setSelection] = useState(null);
  const [loading, setLoading] = useState(!isNew);
  const [loadError, setLoadError] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [wireNotice, setWireNotice] = useState('');
  const [showManifest, setShowManifest] = useState(false);
  const [bumpLevel, setBumpLevel] = useState('patch');
  const [manualVersion, setManualVersion] = useState('');

  useEffect(() => {
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/executable/list`);
        const data = await res.json();
        // the executable_manager reply payload keys the list under `executables`
        setExecutables(Array.isArray(data.executables) ? data.executables : []);
      } catch { setExecutables([]); }
    })();
  }, []);

  // Ontology graph — term list for the picker, STRUCTURAL panels, and the panel
  // index (panel → member specs + completeness, built from HAS_MEMBER edges).
  useEffect(() => {
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/ontology/graph`);
        const data = await res.json();
        const nodes_ = Array.isArray(data.nodes) ? data.nodes : [];
        const edges_ = Array.isArray(data.edges) ? data.edges : [];
        setOntologyTerms(nodes_);
        setPanels(nodes_.filter(n => n.term_class === 'STRUCTURAL'));
        setPanelIndex(buildPanelIndex(nodes_, edges_));
      } catch { setOntologyTerms([]); setPanels([]); setPanelIndex({}); }
    })();
  }, []);

  useEffect(() => {
    if (isNew) return;
    (async () => {
      setLoading(true);
      setLoadError('');
      try {
        const res = await fetch(`${API_BASE}/api/service/list`);
        const data = await res.json();
        const services = Array.isArray(data.services) ? data.services : [];
        const svc = services.find(s => s.name === serviceSlug);
        if (!svc) { setLoadError(`Service '${serviceSlug}' not found.`); return; }
        // list_services stores the slug as `name`; the manifest display name and
        // ontology_version_tag are not persisted — default sensibly, user can edit.
        const flow = cwlToFlow({
          service_id: svc.name,
          name: svc.name,
          version: svc.version_tag,
          description: svc.description || '',
          ontology_version_tag: '',
          workflow_definition: svc.workflow_definition || {},
        }, panelIndex);
        setMeta(flow.meta);
        setNodes(flow.nodes);
        setEdges(flow.edges);
        setManualVersion(bump(svc.version_tag, 'patch') || '');
      } catch (err) {
        setLoadError(err.message || 'Failed to load service');
      } finally {
        setLoading(false);
      }
    })();
    // panelIndex is included so a service loaded before the ontology arrives
    // re-collapses its panels with full member metadata once it's available.
  }, [isNew, serviceSlug, panelIndex]);

  const onNodesChange = useCallback(changes => setNodes(ns => applyNodeChanges(changes, ns)), []);
  const onEdgesChange = useCallback(changes => setEdges(es => applyEdgeChanges(changes, es)), []);

  const onConnect = useCallback(connection => {
    setEdges(es => {
      const dup = es.some(e =>
        e.source === connection.source && e.sourceHandle === connection.sourceHandle &&
        e.target === connection.target && e.targetHandle === connection.targetHandle);
      if (dup) return es;
      return [...es, { id: nextId('e'), ...connection }];
    });
  }, []);

  const onSelectionChange = useCallback(({ nodes: sel }) => {
    setSelection(sel && sel.length === 1 ? sel[0].id : null);
  }, []);

  const updateNodeData = useCallback((id, patch) => {
    setNodes(ns => ns.map(n => (n.id === id ? { ...n, data: { ...n.data, ...patch } } : n)));
  }, []);

  // ── step in/out list editing (keeps edges consistent with handle ids) ──────
  const renameInKey = useCallback((id, idx, value) => {
    const node = nodes.find(n => n.id === id);
    if (!node) return;
    const old = node.data.inKeys[idx];
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, inKeys: n.data.inKeys.map((k, i) => (i === idx ? value : k)) } }
      : n)));
    setEdges(es => es.map(e => (e.target === id && e.targetHandle === old ? { ...e, targetHandle: value } : e)));
  }, [nodes]);

  const renameOutName = useCallback((id, idx, value) => {
    const node = nodes.find(n => n.id === id);
    if (!node) return;
    const old = node.data.outNames[idx];
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, outNames: n.data.outNames.map((k, i) => (i === idx ? value : k)) } }
      : n)));
    setEdges(es => es.map(e => (e.source === id && e.sourceHandle === old ? { ...e, sourceHandle: value } : e)));
  }, [nodes]);

  const removeInKey = useCallback((id, idx) => {
    const node = nodes.find(n => n.id === id);
    if (!node) return;
    const key = node.data.inKeys[idx];
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, inKeys: n.data.inKeys.filter((_, i) => i !== idx) } }
      : n)));
    setEdges(es => es.filter(e => !(e.target === id && e.targetHandle === key)));
  }, [nodes]);

  const removeOutName = useCallback((id, idx) => {
    const node = nodes.find(n => n.id === id);
    if (!node) return;
    const name = node.data.outNames[idx];
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, outNames: n.data.outNames.filter((_, i) => i !== idx) } }
      : n)));
    setEdges(es => es.filter(e => !(e.source === id && e.sourceHandle === name)));
  }, [nodes]);

  const addInKey = useCallback(id => {
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, inKeys: [...n.data.inKeys, `input_${n.data.inKeys.length + 1}`] } }
      : n)));
  }, []);

  const addOutName = useCallback(id => {
    setNodes(ns => ns.map(n => (n.id === id
      ? { ...n, data: { ...n.data, outNames: [...n.data.outNames, `output_${n.data.outNames.length + 1}`] } }
      : n)));
  }, []);

  // Populate a step's in/out handles from its model's definitions.
  //  - merge (default): only ADD missing handles; never touch wired edges.
  //  - replace: reset handles to the model's exact IO, dropping only the edges
  //    whose handle no longer exists.
  const fillStepIO = useCallback((id, { replace = false } = {}) => {
    const node = nodes.find(n => n.id === id);
    if (!node) return;
    const slug = String(node.data.run || '').split(':')[0];
    const executable = executables.find(m => m.executable_id === slug);
    if (!executable) return;
    const { inKeys, outNames, ioMeta } = deriveExecutableIO(executable);
    setNodes(ns => ns.map(n => {
      if (n.id !== id) return n;
      return {
        ...n,
        data: {
          ...n.data,
          inKeys: replace ? inKeys : uniq([...n.data.inKeys, ...inKeys]),
          outNames: replace ? outNames : uniq([...n.data.outNames, ...outNames]),
          ioMeta: { ...(n.data.ioMeta || {}), ...ioMeta },
        },
      };
    }));
    if (replace) {
      const keep = new Set([...inKeys, ...outNames]);
      setEdges(es => es.filter(e => {
        if (e.target === id && !keep.has(e.targetHandle)) return false;
        if (e.source === id && !keep.has(e.sourceHandle)) return false;
        return true;
      }));
    }
  }, [nodes, executables]);

  // Assign an executable to a step AND auto-populate its IO in one step (non-destructive).
  const selectModel = useCallback((id, executableId) => {
    const executable = executables.find(m => m.executable_id === executableId);
    if (!executable) return;
    const run = `${executable.executable_id}:${executable.version || 'latest'}`;
    const { inKeys, outNames, ioMeta } = deriveExecutableIO(executable);
    setNodes(ns => ns.map(n => (n.id === id
      ? {
        ...n,
        data: {
          ...n.data,
          run,
          inKeys: uniq([...n.data.inKeys, ...inKeys]),
          outNames: uniq([...n.data.outNames, ...outNames]),
          ioMeta: { ...(n.data.ioMeta || {}), ...ioMeta },
        },
      }
      : n)));
  }, [executables]);

  // Reorder coalesce sources: swap the two edges feeding (nodeId, handle).
  const reorderRefs = useCallback((nodeId, handle, fromIdx, toIdx) => {
    setEdges(es => {
      const idxs = es.map((e, i) => ({ e, i }))
        .filter(({ e }) => e.target === nodeId && e.targetHandle === handle)
        .map(({ i }) => i);
      if (fromIdx < 0 || toIdx < 0 || fromIdx >= idxs.length || toIdx >= idxs.length) return es;
      const next = [...es];
      [next[idxs[fromIdx]], next[idxs[toIdx]]] = [next[idxs[toIdx]], next[idxs[fromIdx]]];
      return next;
    });
  }, []);

  const deleteNode = useCallback(id => {
    setNodes(ns => ns.filter(n => n.id !== id));
    setEdges(es => es.filter(e => e.source !== id && e.target !== id));
    setSelection(null);
  }, []);

  // ── add nodes ───────────────────────────────────────────────────────────────
  const addInput = useCallback(() => {
    setNodes(ns => [...ns, {
      id: nextId('in'), type: 'wfInput', position: { x: 40, y: 40 + ns.length * 30 },
      data: { name: `input_${ns.filter(n => n.type === 'wfInput').length + 1}`, def: { type: 'float' } },
    }]);
  }, []);

  const addStep = useCallback(() => {
    setNodes(ns => [...ns, {
      id: nextId('step'), type: 'step', position: { x: 380, y: 60 + ns.length * 30 },
      data: {
        stepName: `step_${ns.filter(n => n.type === 'step').length + 1}`,
        run: '', when: '', inKeys: [], outNames: [], extra: {}, unresolved: [],
      },
    }]);
  }, []);

  const addOutput = useCallback(() => {
    setNodes(ns => [...ns, {
      id: nextId('out'), type: 'wfOutput', position: { x: 720, y: 40 + ns.length * 30 },
      data: { name: `output_${ns.filter(n => n.type === 'wfOutput').length + 1}`, def: { type: 'float' }, unresolved: [] },
    }]);
  }, []);

  const autoLayout = useCallback(() => {
    setNodes(ns => [...layoutNodes(ns.map(n => ({ ...n })), edges)]);
  }, [edges]);

  const handleAutoWire = useCallback(() => {
    const { nodes: nn, edges: ee, summary } = autoWire(nodes, edges, executables);
    setNodes(nn);
    setEdges(ee);
    const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    setWireNotice(
      `Auto-wired ${plural(summary.links, 'link')}, created ${plural(summary.inputsCreated, 'workflow input')} `
      + `and ${plural(summary.outputsCreated, 'workflow output')}. Review and rename as needed.`,
    );
  }, [nodes, edges, executables]);

  const validation = useMemo(
    () => validateWorkflow(meta, nodes, edges, executables, panels),
    [meta, nodes, edges, executables, panels],
  );

  const previewVersion = isNew
    ? '1.0.0'
    : (bumpLevel === 'manual' || !parseSemver(meta.baseVersion))
      ? manualVersion || '?'
      : bump(meta.baseVersion, bumpLevel);

  const hasMessages = !!(wireNotice || saveError || validation.errors.length || validation.warnings.length);

  async function handleSave(version) {
    setSaving(true);
    setSaveError('');
    try {
      const manifest = flowToCwl({ ...meta, version }, nodes, edges);
      const res = await fetch(`${API_BASE}/api/service/upload`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ service_manifest: manifest }),
      });
      const data = await res.json();
      if (res.ok) {
        navigate('/services');
      } else if (res.status === 409) {
        setSaveError(`${data.detail || 'Version already exists.'} Pick a higher version and save again.`);
      } else {
        setSaveError(data.detail || data.error || `Upload failed (HTTP ${res.status})`);
      }
    } catch (err) {
      setSaveError(err.message || 'Upload failed');
    } finally {
      setSaving(false);
    }
  }

  if (loading) return <StateMessage state="info" message="Loading service…" />;
  if (loadError) return <StateMessage state="error" message={loadError} />;

  return (
    <div className="animate-slide-in page-stack">
      <PageHeader
        title={isNew ? 'New Service' : `Edit Service — ${serviceSlug}`}
        subtitle="Compose the CWL workflow visually; saving registers a new immutable service version"
        actions={(
          <button className="btn btn-glass" onClick={() => navigate('/services')}>
            <ArrowLeft size={14} /> Back to services
          </button>
        )}
      />

      <SectionCard>
        <Toolbar
          meta={meta} isNew={isNew}
          addInput={addInput} addStep={addStep} addOutput={addOutput} autoLayout={autoLayout}
          onAutoWire={handleAutoWire} onPreview={() => setShowManifest(true)}
          validation={validation}
          bumpLevel={bumpLevel} setBumpLevel={setBumpLevel}
          manualVersion={manualVersion} setManualVersion={setManualVersion}
          onSave={handleSave} saving={saving}
        />
      </SectionCard>

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 320px', gap: '1rem', alignItems: 'start' }}>
        <SectionCard className="se-canvas-card">
          <div style={{ position: 'relative' }}>
            <EditorCanvas
              nodes={nodes} edges={edges}
              onNodesChange={onNodesChange} onEdgesChange={onEdgesChange}
              onConnect={onConnect} onSelectionChange={onSelectionChange}
            />
            {hasMessages && (
              <div className="se-message-overlay" style={{
                position: 'absolute', top: 10, left: 10, right: 10, zIndex: 6,
                display: 'flex', flexDirection: 'column', gap: 6,
                maxHeight: '46%', overflowY: 'auto',
              }}>
                {wireNotice && <StateMessage state="info" message={wireNotice} />}
                {saveError && <StateMessage state="error" message={saveError} />}
                {validation.errors.map((e, i) => <StateMessage key={`e${i}`} state="error" message={e} />)}
                {validation.warnings.map((w, i) => <StateMessage key={`w${i}`} state="warning" message={w} />)}
              </div>
            )}
          </div>
        </SectionCard>
        <SectionCard>
          <PropertyPanel
            selection={selection} meta={meta} setMeta={setMeta} models={executables}
            panels={panels} ontologyTerms={ontologyTerms} panelIndex={panelIndex}
            nodes={nodes} edges={edges}
            updateNodeData={updateNodeData}
            renameInKey={renameInKey} renameOutName={renameOutName}
            removeInKey={removeInKey} removeOutName={removeOutName}
            addInKey={addInKey} addOutName={addOutName}
            selectModel={selectModel} fillStepIO={fillStepIO}
            reorderRefs={reorderRefs} deleteNode={deleteNode}
          />
        </SectionCard>
      </div>

      <Modal
        open={showManifest}
        onClose={() => setShowManifest(false)}
        title="Manifest preview"
        subtitle="Exactly what will be submitted to /service/upload"
        width={880}
      >
        <JsonPreview meta={meta} nodes={nodes} edges={edges} version={previewVersion} />
      </Modal>
    </div>
  );
}
