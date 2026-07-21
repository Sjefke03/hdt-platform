import React, { useState } from 'react';
import { SectionCard } from '../ui/UserUI';

export default function OntologyPanel({ catalog, selectedTermCode, onSelectTermCode, onAddAsOutput }) {
  const [search, setSearch] = useState('');
  const [customCode, setCustomCode] = useState('');

  const filtered = catalog.filter(t =>
    !search ||
    t.termCode.toLowerCase().includes(search.toLowerCase()) ||
    t.displayName.toLowerCase().includes(search.toLowerCase())
  );

  function handleAddCustom() {
    const code = customCode.trim();
    if (!code) return;
    onSelectTermCode(code);
    setCustomCode('');
  }

  return (
    <SectionCard title="Ontology" subtitle="Search & select term codes">
      <input
        value={search}
        onChange={e => setSearch(e.target.value)}
        placeholder="Filter codes…"
        style={{
          width: '100%',
          padding: '0.45rem 0.7rem',
          borderRadius: '8px',
          border: '1px solid rgba(0,0,0,0.1)',
          fontSize: '0.85rem',
          background: 'var(--surface-2)',
          marginBottom: '0.75rem',
          boxSizing: 'border-box',
        }}
      />

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem', marginBottom: '1rem' }}>
        {filtered.map(t => {
          const isSelected = selectedTermCode === t.termCode;
          return (
            <div
              key={t.termCode}
              onClick={() => onSelectTermCode(isSelected ? null : t.termCode)}
              style={{
                padding: '0.5rem 0.7rem',
                borderRadius: '8px',
                cursor: 'pointer',
                background: isSelected ? 'rgba(34,197,94,0.15)' : 'rgba(0,0,0,0.03)',
                border: `1px solid ${isSelected ? 'rgba(34,197,94,0.4)' : 'rgba(0,0,0,0.07)'}`,
                transition: 'all 0.15s',
              }}
            >
              <div style={{ fontSize: '0.82rem', fontWeight: 600, color: 'var(--text-main-light)' }}>
                {t.displayName}
              </div>
              <div style={{ fontSize: '0.73rem', color: 'var(--text-muted-light)', fontFamily: 'monospace' }}>
                {t.termCode}
              </div>
            </div>
          );
        })}
        {filtered.length === 0 && (
          <p style={{ fontSize: '0.82rem', color: 'var(--text-muted-light)', fontStyle: 'italic' }}>
            No matches.
          </p>
        )}
      </div>

      {selectedTermCode && (
        <button
          className="btn btn-primary"
          style={{ width: '100%', marginBottom: '1rem', fontSize: '0.85rem' }}
          onClick={() => onAddAsOutput(selectedTermCode)}
        >
          Add as Output Panel
        </button>
      )}

      <div style={{ borderTop: '1px solid rgba(0,0,0,0.08)', paddingTop: '0.75rem' }}>
        <div style={{ fontSize: '0.78rem', color: 'var(--text-muted-light)', marginBottom: '0.4rem' }}>
          Custom term code
        </div>
        <div style={{ display: 'flex', gap: '0.4rem' }}>
          <input
            value={customCode}
            onChange={e => setCustomCode(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && handleAddCustom()}
            placeholder="MY-CUSTOM-CODE"
            style={{
              flex: 1,
              padding: '0.4rem 0.6rem',
              borderRadius: '6px',
              border: '1px solid rgba(0,0,0,0.1)',
              fontSize: '0.8rem',
              background: 'var(--surface-2)',
              fontFamily: 'monospace',
            }}
          />
          <button
            className="btn btn-glass"
            style={{ fontSize: '0.8rem', padding: '0.4rem 0.7rem' }}
            onClick={handleAddCustom}
          >
            Add
          </button>
        </div>
      </div>
    </SectionCard>
  );
}
