import React, { useEffect } from 'react';
import { createPortal } from 'react-dom';

export default function Modal({ isOpen, onClose, title, children, size = 'lg' }) {
  useEffect(() => {
    // Left empty. We intentionally removed overflow: hidden manipulation
    // because forcing the scrollbar to vanish and reappear actively shifts 
    // the layout width by 15px, causing visual glitches in the SVG grid.
  }, [isOpen]);

  if (!isOpen) return null;

  // Render the modal directly into the body node using a Portal.
  // This physically moves the DOM element outside of any 'overflow: hidden' or 'position: relative' parent constrained windows.
  return createPortal(
    <div 
      className="modal-backdrop"
      style={{
        position: 'fixed',
        top: 0,
        left: 0,
        width: '100vw',
        height: '100vh',
        background: 'rgba(15, 27, 42, 0.55)',
        backdropFilter: 'blur(6px)',
        zIndex: 999999, // Ensure absolute top layer
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center'
      }}
      onClick={onClose}
    >
      <div
        className="modal-content glass-panel"
        style={{
          width: '90%',
          ...(size === 'sm'
            ? { maxWidth: '520px', height: 'auto', maxHeight: '90vh', overflowY: 'auto' }
            : { maxWidth: '1200px', height: '85vh' }),
          background: 'var(--surface)',
          border: '1px solid var(--border)',
          borderRadius: 'var(--radius-lg)',
          position: 'relative',
          padding: '2rem',
          display: 'flex',
          flexDirection: 'column',
          boxShadow: 'var(--shadow-lg)'
        }}
        onClick={(e) => e.stopPropagation()} // Prevent closing when clicking the core module inner
      >
        <button 
          onClick={onClose}
          style={{
            position: 'absolute',
            top: '1.5rem',
            right: '1.5rem',
            background: 'var(--surface-2)',
            border: '1px solid var(--border)',
            borderRadius: '50%',
            width: '40px',
            height: '40px',
            fontSize: '1.5rem',
            color: 'var(--fg-muted)',
            cursor: 'pointer',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 10002,
            transition: 'background 0.2s'
          }}
          onMouseOver={(e) => e.currentTarget.style.background = 'var(--surface-3)'}
          onMouseOut={(e) => e.currentTarget.style.background = 'var(--surface-2)'}
        >
          &times;
        </button>
        
        {title && <h2 style={{ marginTop: 0, marginBottom: '1rem', color: 'var(--text-main-light)', fontSize: '1.5rem' }}>{title}</h2>}
        
        <div style={size === 'sm' ? { width: '100%' } : { flex: 1, position: 'relative', width: '100%', height: '100%', display: 'flex', justifyContent: 'center' }}>
          {children}
        </div>
      </div>
    </div>,
    document.body
  );
}
