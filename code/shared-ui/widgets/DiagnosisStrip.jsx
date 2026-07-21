import React from 'react';
import WidgetBase from './WidgetBase';

/**
 * DiagnosisStrip — horizontal badge strip for diagnoses and advice.
 *
 * @param {{ diagnoses?: Array, advices?: Array }} props
 */
export default function DiagnosisStrip({ diagnoses = [], advices = [] }) {
  return (
    <WidgetBase>
      <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', flexWrap: 'wrap' }}>
      {diagnoses.length > 0 && (
        <>
          <span style={{ fontSize: '0.72rem', fontWeight: 700, color: 'var(--text-muted-light)', textTransform: 'uppercase', letterSpacing: '0.07em' }}>Diagnoses</span>
          {diagnoses.map((d, i) => {
            const present = d.present !== false;
            return (
              <div key={i} title={d.evidence} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', background: present ? 'var(--warn-bg)' : 'var(--ok-bg)', border: `1px solid ${present ? 'var(--warn-line)' : 'var(--ok-line)'}`, borderRadius: 999, padding: '0.25rem 0.85rem', fontSize: '0.78rem', fontWeight: 600, color: present ? 'var(--warn)' : 'var(--ok)' }}>
                <div style={{ width: 6, height: 6, borderRadius: '50%', background: present ? 'var(--warn)' : 'var(--ok)', flexShrink: 0 }} />
                {d.name}
                {d.evidence && <span style={{ fontWeight: 400, opacity: 0.7, fontSize: '0.72rem' }}> · {d.evidence}</span>}
              </div>
            );
          })}
        </>
      )}
      {advices.length > 0 && (
        <>
          <span style={{ fontSize: '0.72rem', fontWeight: 700, color: 'var(--text-muted-light)', textTransform: 'uppercase', letterSpacing: '0.07em', marginLeft: diagnoses.length > 0 ? '0.5rem' : 0 }}>Advice</span>
          {advices.map((a, i) => (
            <div key={i} title={a.message} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', background: 'var(--info-bg)', border: '1px solid var(--info-line)', borderRadius: 999, padding: '0.25rem 0.85rem', fontSize: '0.78rem', fontWeight: 600, color: 'var(--info)' }}>
              <div style={{ width: 6, height: 6, borderRadius: '50%', background: 'var(--info)', flexShrink: 0 }} />
              {a.name}
            </div>
          ))}
        </>
      )}
      </div>
    </WidgetBase>
  );
}
