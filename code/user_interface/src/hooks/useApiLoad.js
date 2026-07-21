import { useState, useEffect, useCallback } from 'react';

// Collapses the repeated page pattern: loading/error state + an async fetch in a
// try/finally that flips loading and captures the error message. `fetcher` is an
// async function that returns the data; `deps` re-runs it (like useEffect deps);
// `initialData` is what `data` holds before the first load. Returns
// { data, loading, error, reload, setData } — setData lets callers do optimistic
// updates while still sharing the load/error plumbing.
export function useApiLoad(fetcher, deps = [], initialData = null) {
  const [data, setData] = useState(initialData);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const reload = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setData(await fetcher());
    } catch (e) {
      setError(e?.message || 'Request failed');
    } finally {
      setLoading(false);
    }
  }, deps); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { reload(); }, [reload]);

  return { data, loading, error, reload, setData };
}
