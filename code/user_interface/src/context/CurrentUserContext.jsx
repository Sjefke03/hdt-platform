// Current-user ("fake login") state for the user UI.
//
// The platform has no real auth — a user is just an `external_identity_id` string,
// and every /user/* API call is already parameterized by it. This provider holds
// which user the UI is currently acting as, fetches the selectable roster from
// GET /api/users, and persists the choice across reloads. App.jsx reads
// `currentUserId` and threads it into every screen; UserSwitcher lets you change it.
import React, { createContext, useContext, useEffect, useState, useCallback } from 'react';

const API_BASE = import.meta.env.VITE_API_URL || '';
const STORAGE_KEY = 'hdt_current_user';
// Used before the roster loads and whenever /api/users is unreachable, so the UI
// (and the Playwright smoke tests, which run without a backend) never crash.
const FALLBACK_USERS = [{ user_id: 'user-001', display_name: 'user-001' }];

const CurrentUserContext = createContext(null);

function readStored() {
  try { return localStorage.getItem(STORAGE_KEY) || null; } catch { return null; }
}

export function CurrentUserProvider({ children }) {
  const [users, setUsers] = useState(FALLBACK_USERS);
  const [currentUserId, setCurrentUserIdState] = useState(() => readStored() || 'user-001');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    fetch(`${API_BASE}/api/users`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((data) => {
        if (cancelled) return;
        const list = Array.isArray(data.users) && data.users.length ? data.users : FALLBACK_USERS;
        setUsers(list);
        // Settle on a valid selection: a stored choice if it still exists, else the
        // already-selected one if valid, else the first user in the roster.
        setCurrentUserIdState((prev) => {
          const stored = readStored();
          if (stored && list.some((u) => u.user_id === stored)) return stored;
          if (prev && list.some((u) => u.user_id === prev)) return prev;
          return list[0].user_id;
        });
      })
      .catch(() => { if (!cancelled) setUsers(FALLBACK_USERS); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);

  const setCurrentUserId = useCallback((id) => {
    setCurrentUserIdState(id);
    try { localStorage.setItem(STORAGE_KEY, id); } catch { /* ignore */ }
  }, []);

  return (
    <CurrentUserContext.Provider value={{ users, currentUserId, setCurrentUserId, loading }}>
      {children}
    </CurrentUserContext.Provider>
  );
}

export function useCurrentUser() {
  const ctx = useContext(CurrentUserContext);
  // Safe fallback if a component renders outside the provider (isolated tests, etc.).
  if (!ctx) {
    return { users: FALLBACK_USERS, currentUserId: 'user-001', setCurrentUserId: () => {}, loading: false };
  }
  return ctx;
}
