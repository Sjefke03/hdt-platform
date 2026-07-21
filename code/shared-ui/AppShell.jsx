// Shared application shell + sidebar for both HDT frontends.
// Source of truth: code/shared-ui/AppShell.jsx — synced into each app's
// src/design-system/ by scripts/sync-design.mjs. Do not edit the synced copy.
//
// Usage:
//   <Router>
//     <AppShell brand={{ title, icon }} navSections={[{ items: [...] }]} user={{ name, email }}>
//       <Routes>…</Routes>
//     </AppShell>
//   </Router>
//
// nav item: { path, icon, label, exact? }  (exact:false → active on path prefix)
import React, { useState, useEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Menu, X, Pin, PinOff } from 'lucide-react';

function NavSections({ sections, onNavigate, collapsed }) {
  const location = useLocation();
  const visible = sections.filter((s) => s.items && s.items.length);
  return (
    <div className="sidebar-nav">
      {visible.map((section, si) => (
        <React.Fragment key={si}>
          {si > 0 && <div style={{ margin: '0.75rem 0', borderTop: '1px solid var(--border)' }} />}
          {section.items.map((item) => {
            const active = item.exact === false
              ? location.pathname.startsWith(item.path)
              : location.pathname === item.path;
            return (
              <Link
                key={item.path}
                to={item.path}
                className={`nav-item ${active ? 'active' : ''} ${collapsed ? 'nav-item-icon-only' : ''}`}
                onClick={onNavigate}
                title={collapsed ? item.label : undefined}
              >
                {item.icon}
                {!collapsed && <span>{item.label}</span>}
              </Link>
            );
          })}
        </React.Fragment>
      ))}
    </div>
  );
}

function Sidebar({ brand, navSections, user, userMenu, isOpen, onClose, collapsed, pinned, onTogglePin, onMouseEnter, onMouseLeave }) {
  return (
    <nav
      className={`sidebar glass ${isOpen ? 'open' : ''} ${collapsed ? 'collapsed' : ''}`}
      onMouseEnter={onMouseEnter}
      onMouseLeave={onMouseLeave}
    >
      <div style={{ display: 'flex', justifyContent: collapsed ? 'center' : 'space-between', alignItems: 'center', marginBottom: '0.5rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', overflow: 'hidden' }}>
          <div style={{ width: 40, height: 40, borderRadius: 'var(--radius-md)', background: 'var(--accent)', color: 'var(--on-accent)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
            {brand?.icon}
          </div>
          {!collapsed && <h2 style={{ margin: 0, fontSize: '1.25rem', lineHeight: 1.1, color: 'var(--accent)', whiteSpace: 'nowrap', overflow: 'hidden' }}>{brand?.title}</h2>}
        </div>
        <button className="btn btn-glass sidebar-close" style={{ padding: '0.4rem' }} onClick={onClose} aria-label="Close menu">
          <X size={18} />
        </button>
      </div>

      <NavSections
        sections={navSections}
        collapsed={collapsed}
        onNavigate={() => { if (typeof window !== 'undefined' && window.innerWidth <= 1024) onClose(); }}
      />

      {(userMenu || user) && (
        <div style={{ marginTop: 'auto', paddingTop: '1.5rem', borderTop: '1px solid var(--border)' }}>
          {userMenu ? (
            // Custom footer control (e.g. the user app's user-switcher). `collapsed`
            // is injected so it can shrink to the icon rail.
            React.isValidElement(userMenu) ? React.cloneElement(userMenu, { collapsed }) : userMenu
          ) : (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: collapsed ? 'center' : 'flex-start', gap: '10px' }}>
              <div style={{ width: 36, height: 36, borderRadius: '50%', background: 'var(--accent)', opacity: 0.2, flexShrink: 0 }} />
              {!collapsed && (
                <div style={{ overflow: 'hidden' }}>
                  <p style={{ margin: 0, fontWeight: 500, fontSize: '0.9rem', color: 'var(--text-main-light)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{user.name}</p>
                  <p className="text-muted" style={{ margin: 0, fontSize: '0.8rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{user.email}</p>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Desktop pin toggle — locks the sidebar expanded (otherwise it expands on hover) */}
      <button
        className={`sidebar-pin-btn ${pinned ? 'pinned' : ''}`}
        onClick={onTogglePin}
        aria-label={pinned ? 'Unpin sidebar' : 'Pin sidebar open'}
        aria-pressed={pinned}
        title={pinned ? 'Unpin sidebar' : 'Pin sidebar open'}
      >
        {pinned ? <Pin size={16} /> : <PinOff size={16} />}
        {!collapsed && <span>{pinned ? 'Pinned' : 'Pin sidebar'}</span>}
      </button>
    </nav>
  );
}

const PIN_STORAGE_KEY = 'hdt-sidebar-pinned';
const HOVER_EXPAND_DELAY_MS = 180;

export default function AppShell({ brand, navSections = [], user, userMenu, children }) {
  const [open, setOpen] = useState(false);
  // User pinned the sidebar open — persisted across reloads.
  const [pinned, setPinned] = useState(() => {
    try { return localStorage.getItem(PIN_STORAGE_KEY) === '1'; } catch { return false; }
  });
  // Cursor is dwelling over the rail (after the hover delay).
  const [hovering, setHovering] = useState(false);
  // Hover-to-expand is a desktop-only affordance; on mobile the sidebar is an
  // off-canvas drawer that must stay full-width when open.
  const [isDesktop, setIsDesktop] = useState(
    () => (typeof window === 'undefined' ? true : window.innerWidth > 1024)
  );
  const hoverTimer = useRef(null);
  const close = () => setOpen(false);

  useEffect(() => {
    try { localStorage.setItem(PIN_STORAGE_KEY, pinned ? '1' : '0'); } catch { /* ignore */ }
  }, [pinned]);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const mq = window.matchMedia('(max-width: 1024px)');
    const onChange = () => setIsDesktop(!mq.matches);
    onChange();
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  useEffect(() => () => clearTimeout(hoverTimer.current), []);

  const handleEnter = () => {
    if (!isDesktop || pinned) return;
    clearTimeout(hoverTimer.current);
    hoverTimer.current = setTimeout(() => setHovering(true), HOVER_EXPAND_DELAY_MS);
  };
  const handleLeave = () => {
    clearTimeout(hoverTimer.current);
    setHovering(false);
  };

  // Collapsed to an icon rail unless pinned, hovered, or on mobile.
  const collapsed = isDesktop && !pinned && !hovering;

  return (
    <div className="app-container">
      {open && <div className="sidebar-scrim" onClick={close} />}
      <Sidebar
        brand={brand}
        navSections={navSections}
        user={user}
        userMenu={userMenu}
        isOpen={open}
        onClose={close}
        collapsed={collapsed}
        pinned={pinned}
        onTogglePin={() => setPinned((p) => !p)}
        onMouseEnter={handleEnter}
        onMouseLeave={handleLeave}
      />
      <main className="main-content">
        <header className="app-mobile-header">
          <button className="btn btn-glass" style={{ padding: '0.5rem' }} onClick={() => setOpen(true)} aria-label="Open menu">
            <Menu size={22} />
          </button>
        </header>
        {children}
      </main>
    </div>
  );
}
