import React, { useMemo } from 'react';
import { JsonBlock } from '../ui/AdminUI';
import { flowToCwl } from './lib/flowToCwl';

export default function JsonPreview({ meta, nodes, edges, version }) {
  const manifest = useMemo(
    () => flowToCwl({ ...meta, version }, nodes, edges),
    [meta, nodes, edges, version],
  );
  return <JsonBlock value={manifest} className="response-block" />;
}
