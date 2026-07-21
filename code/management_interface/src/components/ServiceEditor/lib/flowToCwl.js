// Serialize React Flow editor state back to an HDT-CWL-1.1 service manifest.
//
// Edge array order is the source of truth for coalesce ordering: the first
// edge into a handle is the first coalesce candidate. A single ref serializes
// as a plain string, multiple refs as {coalesce: [...]}.

// Build the manifest ref string for an edge, given a node lookup.
export function edgeRef(edge, nodeById) {
  const src = nodeById[edge.source];
  if (!src) return null;
  if (src.type === 'wfInput') {
    // A panel input fans out to a step's member handles; each such edge serializes
    // as a reference to the synthesized member input (keyed by the target handle =
    // the member's ontology code), not the panel input itself.
    if (src.data.panel && Array.isArray(src.data.members)) {
      const m = src.data.members.find(mm => mm.code === edge.targetHandle);
      if (m) return m.name;
    }
    return src.data.name;
  }
  if (src.type === 'step') return `${src.data.stepName}/${edge.sourceHandle}`;
  return null;
}

// Synthesize the member workflow-inputs a panel node expands into — only members
// actually consumed by a step (an edge from the panel to that member's handle).
// Each carries `memberOf` so cwlToFlow can re-collapse it into the panel node.
function addPanelMemberInputs(inputs, nodes, edges) {
  for (const n of nodes) {
    if (n.type !== 'wfInput' || !n.data.panel || !Array.isArray(n.data.members)) continue;
    const panelCode = n.data.def?.ontologyTermCode;
    const consumed = new Set(edges.filter(e => e.source === n.id).map(e => e.targetHandle));
    for (const m of n.data.members) {
      if (!consumed.has(m.code) || inputs[m.name]) continue;
      inputs[m.name] = { type: m.type || 'object', ontologyTermCode: m.code, memberOf: panelCode };
    }
  }
}

// Ordered refs feeding one handle of one node (+ unresolved refs from import).
export function refsForHandle(node, handle, edges, nodeById) {
  const refs = edges
    .filter(e => e.target === node.id && e.targetHandle === handle)
    .map(e => edgeRef(e, nodeById))
    .filter(Boolean);
  for (const u of node.data.unresolved || []) {
    if (u.key === handle) refs.push(u.ref);
  }
  return refs;
}

function serializeSource(refs) {
  if (refs.length === 0) return null;
  if (refs.length === 1) return refs[0];
  return { coalesce: refs };
}

export function flowToCwl(meta, nodes, edges) {
  const nodeById = Object.fromEntries(nodes.map(n => [n.id, n]));

  const inputs = {};
  for (const n of nodes) {
    if (n.type === 'wfInput' && n.data.name) inputs[n.data.name] = { ...n.data.def };
  }
  // Panel inputs expand into their member inputs (the panel input above keeps the
  // GROUP_COMPLETE trigger + addressable code; members bind the data at run time).
  addPanelMemberInputs(inputs, nodes, edges);

  const steps = {};
  for (const n of nodes) {
    if (n.type !== 'step' || !n.data.stepName) continue;
    const inMap = {};
    const liveKeys = new Set([
      ...n.data.inKeys,
      ...edges.filter(e => e.target === n.id).map(e => e.targetHandle),
    ]);
    // keep original key order first, then any new keys
    const ordered = [...n.data.inKeys, ...[...liveKeys].filter(k => !n.data.inKeys.includes(k))];
    for (const key of ordered) {
      const src = serializeSource(refsForHandle(n, key, edges, nodeById));
      if (src !== null) inMap[key] = src;
    }
    const step = { run: n.data.run, ...(n.data.extra || {}) };
    if (n.data.when) step.when = n.data.when;
    step.in = inMap;
    step.out = [...n.data.outNames];
    steps[n.data.stepName] = step;
  }

  const outputs = {};
  for (const n of nodes) {
    if (n.type !== 'wfOutput' || !n.data.name) continue;
    const src = serializeSource(refsForHandle(n, 'value', edges, nodeById));
    if (n.data.bareString && typeof src === 'string' && Object.keys(n.data.def || {}).length === 0) {
      outputs[n.data.name] = src;  // degenerate form: output declared as a bare string
      continue;
    }
    const def = { ...n.data.def };
    if (src !== null) def.outputSource = src;
    outputs[n.data.name] = def;
  }

  const manifest = {
    service_id: meta.service_id,
    name: meta.name,
    version: meta.version ?? meta.baseVersion,
    description: meta.description || '',
    workflow_definition: { ...meta.passthrough, inputs, outputs, steps },
  };
  if (meta.ontology_version_tag) manifest.ontology_version_tag = meta.ontology_version_tag;
  return manifest;
}
