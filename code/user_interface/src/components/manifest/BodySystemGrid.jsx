import React, { useState } from 'react';

export default function BodySystemGrid({ systems, selectedTermCode, coupledSet, onCoupleOrgan }) {
  const [customOrgans, setCustomOrgans] = useState({});

  const isInteractive = !!selectedTermCode;

  function isCoupled(svgKey, organGroupId) {
    return !!selectedTermCode && coupledSet.has(`${selectedTermCode}|${svgKey}|${organGroupId}`);
  }

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
      {systems.map(sys => (
        <div
          key={sys.svgKey}
          style={{
            background: 'rgba(0,0,0,0.03)',
            border: '1px solid rgba(0,0,0,0.08)',
            borderRadius: '10px',
            padding: '0.75rem',
          }}
        >
          <div style={{
            fontSize: '0.78rem',
            fontWeight: 700,
            color: 'var(--text-muted-light)',
            textTransform: 'uppercase',
            letterSpacing: '0.04em',
            marginBottom: '0.6rem',
          }}>
            {sys.label}
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem' }}>
            {sys.organs.map(organ => {
              const coupled = isCoupled(sys.svgKey, organ);
              return (
                <button
                  key={organ}
                  onClick={() => isInteractive && onCoupleOrgan(sys.svgKey, organ)}
                  style={{
                    padding: '0.3rem 0.7rem',
                    borderRadius: '20px',
                    fontSize: '0.8rem',
                    cursor: isInteractive ? 'pointer' : 'default',
                    background: coupled ? 'rgba(34,197,94,0.25)' : 'var(--surface-2)',
                    border: `1px solid ${coupled ? 'rgba(34,197,94,0.6)' : isInteractive ? 'rgba(34,197,94,0.3)' : 'rgba(0,0,0,0.12)'}`,
                    color: 'var(--text-main-light)',
                    transition: 'all 0.15s',
                    fontWeight: coupled ? 600 : 400,
                  }}
                  onMouseOver={e => {
                    if (isInteractive && !coupled) e.currentTarget.style.borderColor = 'rgba(34,197,94,0.6)';
                  }}
                  onMouseOut={e => {
                    if (isInteractive && !coupled) e.currentTarget.style.borderColor = 'rgba(34,197,94,0.3)';
                  }}
                >
                  {organ}
                </button>
              );
            })}

            {sys.organs.length === 0 && (
              <div style={{ display: 'flex', gap: '0.4rem', width: '100%' }}>
                <input
                  value={customOrgans[sys.svgKey] || ''}
                  onChange={e => setCustomOrgans(prev => ({ ...prev, [sys.svgKey]: e.target.value }))}
                  placeholder="Organ group ID…"
                  style={{
                    flex: 1,
                    padding: '0.3rem 0.6rem',
                    borderRadius: '6px',
                    border: '1px solid rgba(0,0,0,0.1)',
                    fontSize: '0.8rem',
                    background: 'var(--surface-2)',
                  }}
                />
                <button
                  className="btn btn-glass"
                  style={{ fontSize: '0.75rem', padding: '0.3rem 0.6rem' }}
                  onClick={() => {
                    const id = (customOrgans[sys.svgKey] || '').trim();
                    if (id && isInteractive) onCoupleOrgan(sys.svgKey, id);
                  }}
                >
                  Couple
                </button>
              </div>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}
