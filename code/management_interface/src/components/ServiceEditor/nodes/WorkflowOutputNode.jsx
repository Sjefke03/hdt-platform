import React from 'react';
import { Handle, Position } from '@xyflow/react';

export default function WorkflowOutputNode({ data, selected }) {
  return (
    <div className="se-node se-node-output" style={{
      border: `1.5px solid ${selected ? 'var(--primary-color, #4f8cff)' : 'rgba(120,220,160,0.45)'}`,
      borderRadius: 10, padding: '0.5rem 0.75rem', minWidth: 170,
      background: 'rgba(60,170,110,0.12)', fontSize: '0.8rem',
    }}>
      <div style={{ fontSize: '0.65rem', opacity: 0.6, textTransform: 'uppercase', letterSpacing: '0.05em' }}>Output</div>
      <div style={{ fontWeight: 600 }}>{data.name || <em>unnamed</em>}</div>
      <div style={{ fontSize: '0.7rem', opacity: 0.7 }}>
        {data.def?.type || '?'}
        {data.def?.ontologyTermCode && <span> · {data.def.ontologyTermCode}</span>}
      </div>
      <Handle type="target" position={Position.Left} id="value" />
    </div>
  );
}
