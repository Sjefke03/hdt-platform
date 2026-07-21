import { useRef, useState, useEffect } from 'react';

const API_BASE = import.meta.env.VITE_API_URL || '';
const POLL_INTERVAL_MS = 5000;
const POLL_TIMEOUT_MS = 180_000;

export function useExecutableRun(userId, modelId) {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  const pendingRef = useRef(null);
  const startRef = useRef(null);

  useEffect(() => {
    const interval = setInterval(async () => {
      if (!pendingRef.current) return;

      if (Date.now() - startRef.current > POLL_TIMEOUT_MS) {
        pendingRef.current = null;
        setError('No result after 3 minutes — check if the EDES container is built and running.');
        setRunning(false);
        return;
      }

      let responses;
      try {
        responses = await fetch(`${API_BASE}/api/responses`).then(r => r.json());
      } catch {
        return;
      }

      const hit = responses.find(
        r => r.message === 'executable_run_result' && r.payload?.run_id === pendingRef.current
      );
      if (hit) {
        pendingRef.current = null;
        if (hit.payload.error) {
          setError(hit.payload.error);
        } else if (hit.payload.noop) {
          // Zero steps ran — the workflow's conditions weren't met (e.g. a meal what-if
          // with no calibration yet). Surface it plainly; nothing was changed.
          setError('This run executed no steps — its prerequisites were not met (e.g. no calibration yet). Nothing was changed.');
        } else {
          setResult(hit.payload);
        }
        setRunning(false);
      }
    }, POLL_INTERVAL_MS);

    return () => clearInterval(interval);
  }, []);

  async function submit(inputs, runType) {
    setRunning(true);
    setResult(null);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/executable/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ executable_id: modelId, user_id: userId, run_type: runType, inputs }),
      });
      const { run_id } = await res.json();
      startRef.current = Date.now();
      pendingRef.current = run_id;
    } catch (err) {
      setError(err.message);
      setRunning(false);
    }
  }

  function reset() {
    pendingRef.current = null;
    setRunning(false);
    setResult(null);
    setError(null);
  }

  return { running, result, error, submit, reset };
}
