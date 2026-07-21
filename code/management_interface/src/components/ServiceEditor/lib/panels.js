// Panel (grouped-observation) helpers for the service builder.
//
// A panel term (term_class STRUCTURAL — e.g. SNOMED 113076002 "Glucose tolerance
// test", the canonical OGTT panel) is addressable as a SINGLE workflow input. On the
// canvas it is ONE node; in the serialized manifest it EXPANDS into:
//   • the panel input itself, carrying the GROUP_COMPLETE trigger + the addressable
//     ontologyTermCode (the "whole"), and
//   • one member input per HAS_MEMBER analyte (14749-6, 20448-7, dose…), each tagged
//     `memberOf: <panelCode>` — these bind the reconstructed series at run time, so the
//     proven model-binding path (member-code keyed) is untouched.
// cwlToFlow re-collapses the member inputs back into the single panel node on load.

export const slug = s =>
  String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'value';

// A member that needs >1 point is a series (object); a single point is a scalar (float).
export const memberType = (minPoints, dataType) =>
  (Number(minPoints) > 1 || String(dataType).toUpperCase() === 'TIME_SERIES' ? 'object' : 'float');

// Build {panelCode: {code, name, attributes, members:[{code,name,dataType,minPoints,type}]}}
// from the ontology graph (nodes carry attributes incl. completeness; HAS_MEMBER edges
// give the member codes). Member display names are slugged from the member term name.
export function buildPanelIndex(nodes, edges) {
  const byId = Object.fromEntries((nodes || []).map(n => [n.id, n]));
  const byCode = Object.fromEntries((nodes || []).map(n => [n.code, n]));
  const hasMember = {};
  for (const e of edges || []) {
    if (e.type !== 'HAS_MEMBER') continue;
    const src = byId[e.source];
    const tgt = byId[e.target];
    if (!src || !tgt) continue;
    (hasMember[src.code] ||= []).push(tgt.code);
  }
  const index = {};
  for (const p of nodes || []) {
    if (p.term_class !== 'STRUCTURAL') continue;
    const required = p.attributes?.completeness?.required_members || [];
    const minByCode = Object.fromEntries(required.map(m => [m.code, m.min_points]));
    // Prefer the explicit HAS_MEMBER edges; fall back to the completeness member list.
    const codes = hasMember[p.code] || required.map(m => m.code);
    const members = codes.map(code => {
      const t = byCode[code];
      const mp = minByCode[code] ?? 1;
      return { code, name: slug(t?.name || code), dataType: t?.data_type || '', minPoints: mp, type: memberType(mp, t?.data_type) };
    });
    index[p.code] = { code: p.code, name: p.name, attributes: p.attributes || {}, members };
  }
  return index;
}

// Member specs a panel node should carry in its node.data (used by flowToCwl to
// synthesize member inputs and by the property panel to display members).
export function panelMembersFor(panelCode, panelIndex) {
  return (panelIndex?.[panelCode]?.members || []).map(m => ({ ...m }));
}

// Turn a freshly-picked panel term into the node.data patch for a panel input.
export function panelInputData(node, term, panelIndex) {
  const code = term.code;
  return {
    panel: true,
    members: panelMembersFor(code, panelIndex),
    def: {
      ...node.data.def,
      type: 'object',
      ontologyTermCode: code,
      // The panel term is its own trigger: fire on this panel's group-completeness.
      trigger: { type: 'group_complete', panel: code },
    },
  };
}

// True if a workflow-input node represents a panel (set during pick or on collapse).
export const isPanelNode = n => n?.type === 'wfInput' && n?.data?.panel === true;
