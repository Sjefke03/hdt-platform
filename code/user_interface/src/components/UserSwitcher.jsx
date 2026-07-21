// Sidebar-footer user switcher — the UI's "logged in as" control.
// Lists the users from GET /api/users and lets you act as any of them; the choice
// flows through CurrentUserContext to every screen. Rendered by AppShell via its
// `userMenu` slot, which injects the `collapsed` flag when the sidebar is a rail.
import React, { useState, useRef, useEffect } from 'react';
import { ChevronsUpDown, Check, User } from 'lucide-react';
import { useCurrentUser } from '../context/CurrentUserContext';

export default function UserSwitcher({ collapsed = false }) {
  const { users, currentUserId, setCurrentUserId } = useCurrentUser();
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  const current = users.find((u) => u.user_id === currentUserId);
  const label = current?.display_name || currentUserId;

  useEffect(() => {
    if (!open) return undefined;
    function onDoc(e) { if (ref.current && !ref.current.contains(e.target)) setOpen(false); }
    function onKey(e) { if (e.key === 'Escape') setOpen(false); }
    document.addEventListener('mousedown', onDoc);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDoc);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  function pick(id) { setCurrentUserId(id); setOpen(false); }

  const avatar = (
    <div style={{
      width: 36, height: 36, borderRadius: '50%', background: 'var(--accent)',
      color: 'var(--on-accent)', display: 'flex', alignItems: 'center',
      justifyContent: 'center', flexShrink: 0,
    }}>
      <User size={18} />
    </div>
  );

  // Icon-rail mode: just the avatar; hovering the rail expands it to reveal the full control.
  if (collapsed) {
    return <div style={{ display: 'flex', justifyContent: 'center' }} title={label}>{avatar}</div>;
  }

  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        title="Switch user"
        aria-haspopup="listbox"
        aria-expanded={open}
        style={{
          width: '100%', display: 'flex', alignItems: 'center', gap: '10px',
          background: 'transparent', border: '1px solid var(--border)',
          borderRadius: 'var(--radius-md)', padding: '0.4rem 0.55rem', cursor: 'pointer',
          color: 'var(--text-main-light)', textAlign: 'left',
        }}
      >
        {avatar}
        <div style={{ overflow: 'hidden', flex: 1, minWidth: 0 }}>
          <p style={{ margin: 0, fontWeight: 500, fontSize: '0.9rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</p>
          <p className="text-muted" style={{ margin: 0, fontSize: '0.78rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{currentUserId}</p>
        </div>
        <ChevronsUpDown size={16} style={{ flexShrink: 0, opacity: 0.6 }} />
      </button>

      {open && (
        <ul
          role="listbox"
          aria-label="Select user"
          style={{
            position: 'absolute', bottom: 'calc(100% + 6px)', left: 0, right: 0,
            maxHeight: '280px', overflowY: 'auto', margin: 0, padding: '0.3rem', listStyle: 'none',
            background: 'var(--surface, #1b1b1b)', border: '1px solid var(--border-strong, var(--border))',
            borderRadius: 'var(--radius-md)', boxShadow: 'var(--elevation-3, 0 8px 24px rgba(0,0,0,0.35))', zIndex: 1200,
          }}
        >
          {users.map((u) => {
            const active = u.user_id === currentUserId;
            return (
              <li key={u.user_id} role="option" aria-selected={active}>
                <button
                  type="button"
                  onClick={() => pick(u.user_id)}
                  style={{
                    width: '100%', display: 'flex', alignItems: 'center', gap: '8px',
                    background: active ? 'var(--accent-bg, rgba(125,125,125,0.14))' : 'transparent',
                    border: 'none', borderRadius: 'var(--radius-sm, 6px)', padding: '0.45rem 0.5rem',
                    cursor: 'pointer', color: 'var(--fg, var(--text-main-light))', textAlign: 'left',
                  }}
                >
                  <span style={{ width: 16, flexShrink: 0, display: 'inline-flex', color: 'var(--accent)' }}>
                    {active && <Check size={15} />}
                  </span>
                  <span style={{ flex: 1, minWidth: 0 }}>
                    <span style={{ display: 'block', fontSize: '0.86rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{u.display_name || u.user_id}</span>
                    <span className="text-muted" style={{ display: 'block', fontSize: '0.74rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{u.user_id}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
