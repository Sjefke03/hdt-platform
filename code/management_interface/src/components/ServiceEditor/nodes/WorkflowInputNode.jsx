import React from 'react';
import { Handle, Position } from '@xyflow/react';

export default function WorkflowInputNode({ data, selected }) {
  const isPanel = !!data.panel;
  const memberCount = Array.isArray(data.members) ? data.members.length : 0;
  return (
    <div className="se-node se-node-input" style={{
      border: `1.5px solid ${selected
        ? 'var(--primary-color, #4f8cff)'
        : (isPanel ? 'rgba(255,200,80,0.6)' : 'rgba(120,160,255,0.45)')}`,
      borderRadius: 10, padding: '0.5rem 0.75rem', minWidth: 160,
      background: isPanel ? 'rgba(255,200,80,0.1)' : 'rgba(70,110,200,0.12)', fontSize: '0.8rem',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
        <span style={{ fontSize: '0.65rem', opacity: 0.6, textTransform: 'uppercase', letterSpacing: '0.05em' }}>
          {isPanel ? 'Panel' : 'Input'}
        </span>
        {data.def?.trigger && (() => {
          const grp = isPanel || (typeof data.def.trigger === 'object' && data.def.trigger.type === 'group_complete');
          return (
            <span title={grp
              ? `Auto-runs when this panel's observation group is complete`
              : 'Auto-runs the workflow when this observation arrives'} style={{
              fontSize: '0.6rem', padding: '0 0.3rem', borderRadius: 5, lineHeight: 1.6,
              background: 'rgba(255,200,80,0.22)', border: '1px solid rgba(255,200,80,0.5)',
            }}>⚡ {grp ? 'group' : 'trigger'}</span>
          );
        })()}
      </div>
      <div style={{ fontWeight: 600 }}>{data.name || <em>unnamed</em>}</div>
      <div style={{ fontSize: '0.7rem', opacity: 0.7 }}>
        {isPanel ? `panel · ${memberCount} member${memberCount === 1 ? '' : 's'}` : (data.def?.type || '?')}
        {data.def?.ontologyTermCode && <span> · {data.def.ontologyTermCode}</span>}
      </div>
      <Handle type="source" position={Position.Right} id="value" />
    </div>
  );
}
