import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useExecutableRun } from '../../hooks/useExecutableRun';
import { WidgetInteractionProvider, useWidgetInteraction, buildInputs } from '@ds/widgets';

const API_BASE = import.meta.env.VITE_API_URL || '';

// Normalises a run/result payload into the flat { termCode: data } map plus
// sibling diagnoses/advices arrays. Tolerates the model-result envelope where
// outputs are nested one level deeper ({ outputs: { ... } }).
function pickOutputs(payload) {
  if (!payload) return { outputs: {}, diagnoses: [], advices: [] };
  const o = payload.outputs && typeof payload.outputs === 'object' ? payload.outputs : payload;
  const inner = o.outputs && typeof o.outputs === 'object' && !Array.isArray(o.outputs) ? o.outputs : o;
  return {
    outputs: inner,
    diagnoses: inner.diagnoses ?? o.diagnoses ?? [],
    advices: inner.advices ?? o.advices ?? [],
  };
}

// Wraps a dashboard with shared interaction state: the run list (cases), the
// currently-displayed outputs (selected historical run OR a just-completed live
// run), a generic input draft that control widgets read/write, the user's fitted
// calibration parameters, and a runSimulation() that submits via useExecutableRun and
// surfaces the result back into the same dashboard's output widgets.
export function DashboardInteractionProvider({
  modelId, userId = 'user-001', serviceId, initialRuns = [], children,
}) {
  const [runs, setRuns]                 = useState(initialRuns);
  const [selectedRunId, setSelectedRunId] = useState(null);
  const [viewMode, setViewMode]         = useState('history'); // 'history' | 'live'
  const [liveResult, setLiveResult]     = useState(null);
  const [draft, setDraftState]          = useState({});
  const [fittedParams, setFittedParams] = useState(null);
  const [serviceTerms, setServiceTerms] = useState([]);

  const { running, result, error: runError, submit } = useExecutableRun(userId, modelId);

  const refreshRuns = useCallback(async () => {
    if (!userId) return;
    try {
      const data = await fetch(`${API_BASE}/api/user/runs?user_id=${encodeURIComponent(userId)}`).then(r => r.json());
      const all = data.runs ?? [];
      const filtered = modelId ? all.filter(r => r.executable_id === modelId) : all;
      setRuns(filtered);
      return filtered;
    } catch {
      return runs;
    }
  }, [userId, modelId, runs]);

  const refreshParams = useCallback(async () => {
    if (!userId || !modelId) return;
    try {
      const data = await fetch(
        `${API_BASE}/api/user/params?user_id=${encodeURIComponent(userId)}&executable_id=${encodeURIComponent(modelId)}`,
      ).then(r => r.json());
      if (data.params) setFittedParams(data.params);
    } catch { /* ignore */ }
  }, [userId, modelId]);

  // Initial load of fitted calibration parameters.
  useEffect(() => { refreshParams(); }, [refreshParams]);

  // Load the service's declared INPUT/OUTPUT terms (with data_type + attributes)
  // so the control widgets can build model inputs generically from the ontology.
  useEffect(() => {
    if (!serviceId) return;
    let live = true;
    fetch(`${API_BASE}/api/service/${encodeURIComponent(serviceId)}/terms`)
      .then(r => r.json())
      .then(d => { if (live) setServiceTerms(d.terms ?? []); })
      .catch(() => {});
    return () => { live = false; };
  }, [serviceId]);

  // Default selection: newest COMPLETED run, once runs are known.
  useEffect(() => {
    if (selectedRunId || viewMode === 'live') return;
    const latest = runs.find(r => r.status === 'COMPLETED');
    if (latest) setSelectedRunId(latest.run_id);
  }, [runs, selectedRunId, viewMode]);

  // When a live run completes, show it and refresh the case list + params.
  useEffect(() => {
    if (!result || result.error) return;
    setLiveResult(result);
    setViewMode('live');
    refreshRuns();
    refreshParams();
  }, [result]); // eslint-disable-line react-hooks/exhaustive-deps

  const selectRun = useCallback((runId) => {
    setSelectedRunId(runId);
    setViewMode('history');
  }, []);

  const setDraftField = useCallback((key, value) => {
    setDraftState(prev => ({ ...prev, [key]: value }));
  }, []);

  const patchDraft = useCallback((patch) => {
    setDraftState(prev => ({ ...prev, ...patch }));
  }, []);

  const resetDraft = useCallback(() => setDraftState({}), []);

  const runSimulation = useCallback((inputs, runType = 'simulation') => {
    submit(inputs, runType);
  }, [submit]);

  // Build the run payload generically from the service's declared input terms +
  // the shared draft + fitted params, then submit. No model-specific code.
  const runScenario = useCallback(() => {
    submit(buildInputs(serviceTerms, draft, fittedParams), 'simulation');
  }, [submit, serviceTerms, draft, fittedParams]);

  const selectedRun = useMemo(
    () => runs.find(r => r.run_id === selectedRunId) ?? null,
    [runs, selectedRunId],
  );

  const active = useMemo(() => {
    const source = viewMode === 'live' && liveResult ? liveResult : selectedRun;
    return pickOutputs(source);
  }, [viewMode, liveResult, selectedRun]);

  const value = useMemo(() => ({
    modelId, userId, serviceId,
    runs, selectedRunId, viewMode, selectRun, refreshRuns,
    outputs: active.outputs, diagnoses: active.diagnoses, advices: active.advices,
    hasResult: Object.keys(active.outputs).length > 0,
    draft, setDraftField, patchDraft, resetDraft,
    fittedParams, setFittedParams, refreshParams,
    serviceTerms,
    running, runError, runSimulation, runScenario,
    liveRunId: liveResult?.run_id ?? null,
  }), [
    modelId, userId, serviceId, runs, selectedRunId, viewMode, selectRun, refreshRuns,
    active, draft, setDraftField, patchDraft, resetDraft, fittedParams, refreshParams,
    serviceTerms, running, runError, runSimulation, runScenario, liveResult,
  ]);

  return (
    <WidgetInteractionProvider value={value}>
      {children}
    </WidgetInteractionProvider>
  );
}

// Back-compat alias: the dashboard interaction now flows through the shared
// WidgetInteractionContext (so widgets moved into @ds/widgets can consume it).
export function useDashboardInteraction() {
  return useWidgetInteraction();
}

export { pickOutputs };
