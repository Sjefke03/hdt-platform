import { useState, useEffect, useCallback } from 'react';

const API_BASE = import.meta.env.VITE_API_URL || '';

export function useRunHistory(userId, modelId) {
  const [canonicalRuns, setCanonicalRuns] = useState([]);
  const [hypotheticalRuns, setHypotheticalRuns] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/user/runs?user_id=${encodeURIComponent(userId)}`);
      const data = await res.json();
      const runs = (data.runs || []).filter(r => r.executable_id === modelId);
      setCanonicalRuns(runs.filter(r => r.run_type === 'calibration' || r.run_type === 'auto_trigger'));
      setHypotheticalRuns(runs.filter(r => r.run_type === 'simulation'));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, [userId, modelId]);

  useEffect(() => { refresh(); }, [refresh]);

  return { canonicalRuns, hypotheticalRuns, loading, error, refresh };
}
