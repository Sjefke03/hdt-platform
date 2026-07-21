import React from 'react';
import { Handle, Position } from '@xyflow/react';

const ROW_H = 26;

// Short label + accent colour per ontology data_type. Handle colour makes the
// graph self-documenting and mis-wiring (e.g. a TIME_SERIES into a SCALAR)
// visually obvious.
const DT = {
  SCALAR:      { tag: 'num',  color: '#4f8cff' },
  TIME_SERIES: { tag: 'ts',   color: '#3fb950' },
  CATEGORICAL: { tag: 'cat',  color: '#a371f7' },
  CONCEPT:     { tag: 'obj',  color: '#d29922' },
  BOOLEAN:     { tag: 'bool', color: '#2dd4bf' },
};
const dtInfo = dt => DT[(dt || '').toUpperCase()] || { tag: '', color: 'rgba(150,150,150,0.8)' };

// A dark pill with bright coloured text reads clearly on any node/theme background.
const chipStyle = (color, side) => ({
  [side]: 4, fontSize: '0.58rem', fontWeight: 700, lineHeight: 1.5,
  padding: '0 0.3rem', borderRadius: 4,
  background: 'rgba(18,20,26,0.88)', color, border: `1px solid ${color}`,
});

// A workflow step bound to a registered model. Left handles = `in` keys
// (literal manifest keys — term codes or param names), right handles = `out`
// names. Handle ids ARE the manifest keys so serialization is lossless.
export default function StepNode({ data, selected }) {
  const ioMeta = data.ioMeta || {};
  const rows = Math.max(data.inKeys.length, data.outNames.length, 1);
  return (
    <div className="se-node se-node-step" style={{
      border: `1.5px solid ${selected ? 'var(--primary-color, #4f8cff)' : 'rgba(200,160,90,0.5)'}`,
      borderRadius: 10, minWidth: 300, maxWidth: 340, fontSize: '0.8rem',
      background: 'rgba(190,140,60,0.12)',
      paddingBottom: 6,
    }}>
      <div style={{ padding: '0.5rem 0.75rem 0.25rem' }}>
        <div style={{ fontSize: '0.65rem', opacity: 0.6, textTransform: 'uppercase', letterSpacing: '0.05em' }}>
          Step{data.when ? ' · conditional' : ''}
        </div>
        <div style={{ fontWeight: 600 }}>{data.stepName || <em>unnamed</em>}</div>
        <div style={{ fontSize: '0.7rem', opacity: 0.75 }}>{data.run || <em>no model</em>}</div>
        {data.when && (
          <div style={{
            fontSize: '0.66rem', marginTop: 2, padding: '0.1rem 0.3rem', borderRadius: 4,
            background: 'rgba(255,200,80,0.18)', display: 'inline-block',
          }}>
            when: <code>{data.when}</code>
          </div>
        )}
      </div>
      <div style={{ position: 'relative', height: rows * ROW_H }}>
        {data.inKeys.map((key, i) => {
          const m = ioMeta[key] || {};
          const { tag, color } = dtInfo(m.dataType);
          const label = m.name || key;
          return (
            <React.Fragment key={`in-${key}`}>
              <Handle type="target" position={Position.Left} id={key}
                style={{ top: i * ROW_H + 13, position: 'absolute', background: color, borderColor: color }} />
              <div style={{ position: 'absolute', top: i * ROW_H + 3, left: 12, right: '50%', display: 'flex', alignItems: 'center', gap: 3, fontSize: '0.7rem' }}>
                {tag && <span style={chipStyle(color, 'marginRight')}>{tag}</span>}
                <span title={`${key}${m.dataType ? ' · ' + m.dataType : ''}${m.unit ? ' · ' + m.unit : ''}${m.required ? ' · required' : ''}`}
                  style={{ opacity: 0.9, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {label}{m.unit ? ` (${m.unit})` : ''}
                </span>
                {m.required && <span style={{ color: '#f85149' }} title="required">•</span>}
              </div>
            </React.Fragment>
          );
        })}
        {data.outNames.map((name, i) => {
          const m = ioMeta[name] || {};
          const { tag, color } = dtInfo(m.dataType);
          const label = m.name || name;
          return (
            <React.Fragment key={`out-${name}`}>
              <Handle type="source" position={Position.Right} id={name}
                style={{ top: i * ROW_H + 13, position: 'absolute', background: color, borderColor: color }} />
              <div style={{ position: 'absolute', top: i * ROW_H + 3, left: '50%', right: 12, display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 3, fontSize: '0.7rem' }}>
                <span title={`${name}${m.dataType ? ' · ' + m.dataType : ''}`}
                  style={{ opacity: 0.9, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', textAlign: 'right' }}>
                  {label}
                </span>
                {tag && <span style={chipStyle(color, 'marginLeft')}>{tag}</span>}
              </div>
            </React.Fragment>
          );
        })}
      </div>
    </div>
  );
}
