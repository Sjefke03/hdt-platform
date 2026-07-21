// Layered topological layout — mirrors the dependency graph the orchestrator
// builds (engine._build_graph): column = topological depth. Workflow inputs
// sit in column 0, steps at 1 + max depth of their step dependencies,
// workflow outputs in the final column. Deterministic and dependency-free;
// swap in @dagrejs/dagre if workflows ever outgrow this.

const COL_W = 320;
const X0 = 40;
const Y0 = 40;

function nodeHeight(node) {
  if (node.type === 'step') {
    const handles = Math.max(node.data.inKeys.length, node.data.outNames.length, 1);
    return 70 + handles * 26;
  }
  return 78;
}

export function layoutNodes(nodes, edges) {
  const stepNodes = nodes.filter(n => n.type === 'step');
  const stepIds = new Set(stepNodes.map(n => n.id));

  // step → set of step deps (via edges)
  const deps = {};
  for (const n of stepNodes) deps[n.id] = new Set();
  for (const e of edges) {
    if (stepIds.has(e.target) && stepIds.has(e.source)) deps[e.target].add(e.source);
  }

  // topological depth (cycles fall out at maxIter; validation flags them)
  const depth = {};
  let changed = true, iter = 0;
  for (const n of stepNodes) depth[n.id] = 0;
  while (changed && iter < stepNodes.length + 1) {
    changed = false; iter += 1;
    for (const n of stepNodes) {
      for (const d of deps[n.id]) {
        if (depth[n.id] < depth[d] + 1) { depth[n.id] = depth[d] + 1; changed = true; }
      }
    }
  }
  const maxDepth = stepNodes.length ? Math.max(...Object.values(depth)) : 0;

  const columns = {}; // colIndex → nodes
  for (const n of nodes) {
    let col;
    if (n.type === 'wfInput') col = 0;
    else if (n.type === 'step') col = 1 + depth[n.id];
    else col = maxDepth + 2;
    (columns[col] ||= []).push(n);
  }

  for (const [col, colNodes] of Object.entries(columns)) {
    let y = Y0;
    for (const n of colNodes) {
      n.position = { x: X0 + Number(col) * COL_W, y };
      y += nodeHeight(n) + 28;
    }
  }
  return nodes;
}
