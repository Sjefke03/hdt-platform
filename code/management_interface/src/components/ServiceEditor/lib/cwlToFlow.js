// Parse an HDT-CWL-1.1 service manifest into React Flow nodes + edges.
//
// Node ids are stable generated ids (in_0, step_1, out_2, …) — names live in
// node data so renaming never breaks edges. Handle ids are the literal
// manifest keys (step `in` keys may be ontology term codes OR param names;
// both round-trip losslessly).

import { layoutNodes } from './layout';
import { slug, panelMembersFor } from './panels';

let _seq = 0;
export function nextId(prefix) {
  _seq += 1;
  return `${prefix}_${_seq}`;
}

// Inverse of flowToCwl's panel expansion: fold member inputs (those carrying
// `memberOf`) back into the single panel node they belong to, rerouting their step
// edges to originate from the panel node. The panel input keeps its GROUP_COMPLETE
// trigger; member metadata is preserved (and enriched from the ontology panelIndex).
function collapsePanels(nodes, edges, panelIndex) {
  const memberNodes = nodes.filter(n => n.type === 'wfInput' && n.data.def?.memberOf);

  // No expanded members: still mark any STRUCTURAL panel input so it renders as a panel.
  if (memberNodes.length === 0) {
    for (const n of nodes) {
      const code = n.type === 'wfInput' ? n.data.def?.ontologyTermCode : null;
      if (code && panelIndex[code]) {
        n.data.panel = true;
        if (!n.data.members) n.data.members = panelMembersFor(code, panelIndex);
      }
    }
    return { nodes, edges };
  }

  const membersByPanel = {};
  for (const m of memberNodes) (membersByPanel[m.data.def.memberOf] ||= []).push(m);

  const removeIds = new Set();
  let nextNodes = [...nodes];
  let nextEdges = [...edges];

  for (const [panelCode, mems] of Object.entries(membersByPanel)) {
    let panelNode = nextNodes.find(n => n.type === 'wfInput' && n.data.def?.ontologyTermCode === panelCode);
    if (!panelNode) {
      // member inputs without an explicit panel input — synthesize the panel node
      panelNode = {
        id: nextId('in'), type: 'wfInput', position: { x: 0, y: 0 },
        data: { name: slug(panelIndex[panelCode]?.name || panelCode), def: { type: 'object', ontologyTermCode: panelCode } },
      };
      nextNodes.push(panelNode);
    }
    panelNode.data.panel = true;
    if (!(panelNode.data.def.trigger && panelNode.data.def.trigger.type === 'group_complete')) {
      panelNode.data.def = { ...panelNode.data.def, trigger: { type: 'group_complete', panel: panelCode } };
    }
    const idxMembers = Object.fromEntries((panelIndex[panelCode]?.members || []).map(m => [m.code, m]));
    panelNode.data.members = mems.map(m => {
      const code = m.data.def.ontologyTermCode;
      const ix = idxMembers[code] || {};
      return { code, name: m.data.name, type: m.data.def.type || ix.type || 'object', dataType: ix.dataType || '', minPoints: ix.minPoints ?? 1 };
    });
    for (const m of mems) {
      removeIds.add(m.id);
      nextEdges = nextEdges.map(e => (e.source === m.id ? { ...e, source: panelNode.id, sourceHandle: 'value' } : e));
    }
  }

  nextNodes = nextNodes.filter(n => !removeIds.has(n.id));
  nextEdges = nextEdges.filter(e => !removeIds.has(e.target));
  return { nodes: nextNodes, edges: nextEdges };
}

// Return ordered source refs from a step-input / outputSource definition.
// Accepts the degenerate forms the orchestrator engine accepts:
//   "step/out" | "input_name" | {coalesce: [...]} | {source: "..."}
export function iterSources(source) {
  if (typeof source === 'string') return source ? [source] : [];
  if (source && typeof source === 'object') {
    if (Array.isArray(source.coalesce)) return source.coalesce.filter(s => typeof s === 'string');
    if (typeof source.source === 'string') return source.source ? [source.source] : [];
  }
  return [];
}

export function cwlToFlow(serviceManifest, panelIndex = {}) {
  const manifest = serviceManifest || {};
  const wf = manifest.workflow_definition || {};
  const inputs = wf.inputs || {};
  const outputs = wf.outputs || {};
  const steps = wf.steps || {};

  // Everything in workflow_definition except inputs/outputs/steps passes through
  const passthrough = {};
  for (const [k, v] of Object.entries(wf)) {
    if (k !== 'inputs' && k !== 'outputs' && k !== 'steps') passthrough[k] = v;
  }
  if (!('class' in passthrough)) passthrough.class = 'Workflow';
  if (!('cwlVersion' in passthrough)) passthrough.cwlVersion = 'HDT-CWL-1.1';

  const meta = {
    service_id: manifest.service_id || '',
    name: manifest.name || '',
    description: manifest.description || '',
    ontology_version_tag: manifest.ontology_version_tag || '',
    baseVersion: manifest.version || '',
    passthrough,
  };

  const nodes = [];
  const edges = [];
  const inputNodeByName = {};
  const stepNodeByName = {};

  for (const [name, def] of Object.entries(inputs)) {
    const id = nextId('in');
    inputNodeByName[name] = id;
    nodes.push({
      id, type: 'wfInput', position: { x: 0, y: 0 },
      data: { name, def: { ...(typeof def === 'object' && def ? def : { type: def }) } },
    });
  }

  for (const [stepName, step] of Object.entries(steps)) {
    const id = nextId('step');
    stepNodeByName[stepName] = id;
    const { run = '', when = '', in: inMap = {}, out = [], ...extra } = step || {};
    nodes.push({
      id, type: 'step', position: { x: 0, y: 0 },
      data: {
        stepName,
        run,
        when: when || '',
        inKeys: Object.keys(inMap),
        outNames: Array.isArray(out) ? [...out] : [],
        extra,                 // unknown step fields, preserved verbatim
        unresolved: [],        // refs we couldn't map to a node (kept for export)
      },
    });
  }

  // Edges from step inputs. Edge array order preserves coalesce order.
  function addEdgesFor(targetId, targetHandle, sourceDef, unresolvedSink) {
    for (const ref of iterSources(sourceDef)) {
      const slash = ref.indexOf('/');
      if (slash > 0 && stepNodeByName[ref.slice(0, slash)]) {
        const srcStep = ref.slice(0, slash);
        const outName = ref.slice(slash + 1);
        edges.push({
          id: nextId('e'),
          source: stepNodeByName[srcStep], sourceHandle: outName,
          target: targetId, targetHandle,
        });
      } else if (inputNodeByName[ref]) {
        edges.push({
          id: nextId('e'),
          source: inputNodeByName[ref], sourceHandle: 'value',
          target: targetId, targetHandle,
        });
      } else {
        unresolvedSink.push({ key: targetHandle, ref });
      }
    }
  }

  for (const [stepName, step] of Object.entries(steps)) {
    const node = nodes.find(n => n.id === stepNodeByName[stepName]);
    for (const [inKey, sourceDef] of Object.entries(step?.in || {})) {
      addEdgesFor(node.id, inKey, sourceDef, node.data.unresolved);
    }
  }

  for (const [name, def] of Object.entries(outputs)) {
    const id = nextId('out');
    const isObj = typeof def === 'object' && def !== null;
    const { outputSource, source, ...rest } = isObj ? def : {};
    const node = {
      id, type: 'wfOutput', position: { x: 0, y: 0 },
      data: { name, def: isObj ? rest : {}, bareString: !isObj, unresolved: [] },
    };
    nodes.push(node);
    const src = isObj ? (outputSource ?? source ?? '') : def;
    addEdgesFor(id, 'value', src, node.data.unresolved);
  }

  const collapsed = collapsePanels(nodes, edges, panelIndex || {});
  layoutNodes(collapsed.nodes, collapsed.edges);
  return { meta, nodes: collapsed.nodes, edges: collapsed.edges };
}
