import React, { useMemo } from 'react';
import { ReactFlow, Background, Controls, MiniMap, MarkerType } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import WorkflowInputNode from './nodes/WorkflowInputNode';
import StepNode from './nodes/StepNode';
import WorkflowOutputNode from './nodes/WorkflowOutputNode';

const NODE_TYPES = { wfInput: WorkflowInputNode, step: StepNode, wfOutput: WorkflowOutputNode };

export default function EditorCanvas({
  nodes, edges, onNodesChange, onEdgesChange, onConnect, onSelectionChange,
}) {
  const styledEdges = useMemo(
    () => edges.map(e => ({ ...e, markerEnd: { type: MarkerType.ArrowClosed } })),
    [edges],
  );

  return (
    <div style={{ height: '60vh', minHeight: 420, borderRadius: 12, overflow: 'hidden' }}>
      <ReactFlow
        nodes={nodes}
        edges={styledEdges}
        nodeTypes={NODE_TYPES}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onConnect={onConnect}
        onSelectionChange={onSelectionChange}
        isValidConnection={(conn) => conn.source !== conn.target}
        fitView
        deleteKeyCode={['Backspace', 'Delete']}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={18} />
        <Controls />
        <MiniMap pannable zoomable />
      </ReactFlow>
    </div>
  );
}
