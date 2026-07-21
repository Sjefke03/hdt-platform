// Editor-side workflow validation. Stricter than the orchestrator on purpose:
// the engine never errors on cycles — get_ready_steps simply never schedules
// them and the workflow deadlocks silently — so cycles MUST be caught here.

export function validateWorkflow(meta, nodes, edges, models, panels) {
  const errors = [];
  const warnings = [];

  if (!meta.service_id) errors.push('Service ID is required.');
  if (!meta.name) errors.push('Service name is required.');

  const stepNodes = nodes.filter(n => n.type === 'step');
  const inputNodes = nodes.filter(n => n.type === 'wfInput');
  const outputNodes = nodes.filter(n => n.type === 'wfOutput');

  if (stepNodes.length === 0) errors.push('Workflow must contain at least one step.');

  // duplicate names
  for (const [label, list] of [
    ['step', stepNodes.map(n => n.data.stepName)],
    ['workflow input', inputNodes.map(n => n.data.name)],
    ['workflow output', outputNodes.map(n => n.data.name)],
  ]) {
    const seen = new Set();
    for (const name of list) {
      if (!name) errors.push(`A ${label} has no name.`);
      else if (seen.has(name)) errors.push(`Duplicate ${label} name: '${name}'.`);
      seen.add(name);
    }
  }

  // unknown executable slugs
  const knownExecutables = new Set((models || []).map(m => m.executable_id));
  for (const n of stepNodes) {
    const slug = String(n.data.run || '').split(':')[0];
    if (!slug) errors.push(`Step '${n.data.stepName}' has no executable assigned.`);
    else if (knownExecutables.size > 0 && !knownExecutables.has(slug)) {
      errors.push(`Step '${n.data.stepName}' references unregistered executable '${slug}'.`);
    }
  }

  // cycle detection (Kahn) over step→step edges
  const stepIds = new Set(stepNodes.map(n => n.id));
  const indeg = {};
  const adj = {};
  for (const id of stepIds) { indeg[id] = 0; adj[id] = []; }
  for (const e of edges) {
    if (stepIds.has(e.source) && stepIds.has(e.target) && e.source !== e.target) {
      adj[e.source].push(e.target);
      indeg[e.target] += 1;
    } else if (stepIds.has(e.source) && e.source === e.target) {
      indeg[e.target] += 1; // self-loop counts as a cycle
    }
  }
  const queue = [...stepIds].filter(id => indeg[id] === 0);
  let visited = 0;
  while (queue.length) {
    const id = queue.shift();
    visited += 1;
    for (const next of adj[id]) {
      indeg[next] -= 1;
      if (indeg[next] === 0) queue.push(next);
    }
  }
  if (visited < stepIds.size) {
    errors.push('Workflow contains a cycle — the orchestrator would deadlock. Remove the circular dependency.');
  }

  // a trigger input can only match incoming observations if it has a term code
  const panelByCode = Object.fromEntries((panels || []).map(p => [p.code, p]));
  for (const n of inputNodes) {
    const trig = n.data.def?.trigger;
    if (!trig) continue;
    if (!n.data.def?.ontologyTermCode) {
      warnings.push(`Workflow input '${n.data.name}' is marked as a trigger but has no ontology term code — it can never match an observation.`);
    }
    if (typeof trig === 'object' && trig.type === 'group_complete') {
      if (!trig.panel) {
        errors.push(`Workflow input '${n.data.name}' is a group-completeness trigger but no panel is selected.`);
      } else if ((panels || []).length > 0) {
        const p = panelByCode[trig.panel];
        if (!p) errors.push(`Group trigger on '${n.data.name}' references unknown panel term '${trig.panel}'.`);
        else if (p.term_class !== 'STRUCTURAL') warnings.push(`Group trigger panel '${trig.panel}' is not a STRUCTURAL term.`);
      }
    }
  }

  // a panel input must fan out to a step (else it triggers but delivers no data)
  for (const n of inputNodes) {
    if (!n.data.panel) continue;
    if (!edges.some(e => e.source === n.id)) {
      warnings.push(`Panel input '${n.data.name}' isn't wired to a step — it will trigger on group completeness but deliver no data. Add a model step and Auto-wire (it fans the panel out to the model's member inputs).`);
    }
  }

  // workflow outputs must be fed
  for (const n of outputNodes) {
    const fed = edges.some(e => e.target === n.id) || (n.data.unresolved || []).length > 0;
    if (!fed) errors.push(`Workflow output '${n.data.name}' has no source connected.`);
  }

  // required model inputs without an edge → warning (when-gated steps may
  // legitimately receive nulls at runtime)
  const modelBySlug = Object.fromEntries((models || []).map(m => [m.executable_id, m]));
  for (const n of stepNodes) {
    const slug = String(n.data.run || '').split(':')[0];
    const defs = modelBySlug[slug]?.definitions || [];
    const requiredInputs = defs.filter(d => d.type === 'INPUT' && d.required !== false);
    for (const d of requiredInputs) {
      const code = d.ontology_term_code;
      const hasKey = n.data.inKeys.includes(code);
      const hasEdge = edges.some(e => e.target === n.id && e.targetHandle === code);
      const hasUnresolved = (n.data.unresolved || []).some(u => u.key === code);
      if (hasKey && !hasEdge && !hasUnresolved) {
        warnings.push(`Step '${n.data.stepName}': required input '${code}' is not connected.`);
      }
    }
    // in-keys that exist but have nothing connected won't serialize at all
    for (const key of n.data.inKeys) {
      const hasEdge = edges.some(e => e.target === n.id && e.targetHandle === key);
      const hasUnresolved = (n.data.unresolved || []).some(u => u.key === key);
      if (!hasEdge && !hasUnresolved) {
        warnings.push(`Step '${n.data.stepName}': input '${key}' is unconnected and will be omitted.`);
      }
    }
  }

  // unresolved refs kept from import (point at renamed/deleted things)
  for (const n of nodes) {
    for (const u of n.data.unresolved || []) {
      warnings.push(`'${n.data.stepName || n.data.name}': source '${u.ref}' (for '${u.key}') does not match any input or step output.`);
    }
  }

  // data-type mismatch across a wired step→step edge (e.g. TIME_SERIES → SCALAR)
  const dtOf = (stepNode, code) => {
    const slug = String(stepNode.data.run || '').split(':')[0];
    const d = (modelBySlug[slug]?.definitions || []).find(x => x.ontology_term_code === code);
    return d?.data_type ? String(d.data_type).toUpperCase() : '';
  };
  const stepById = Object.fromEntries(stepNodes.map(n => [n.id, n]));
  for (const e of edges) {
    const src = stepById[e.source];
    const tgt = stepById[e.target];
    if (!src || !tgt) continue;
    const srcDt = dtOf(src, e.sourceHandle);
    const tgtDt = dtOf(tgt, e.targetHandle);
    if (srcDt && tgtDt && srcDt !== tgtDt) {
      warnings.push(`Type mismatch: '${src.data.stepName}/${e.sourceHandle}' (${srcDt}) feeds '${tgt.data.stepName}' input '${e.targetHandle}' (${tgtDt}).`);
    }
  }

  return { errors, warnings };
}
