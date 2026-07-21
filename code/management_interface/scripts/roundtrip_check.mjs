// Round-trip check: manifest → cwlToFlow → flowToCwl must preserve semantics.
// Object key order is ignored; array order matters (coalesce ordering).
// Run: npx esbuild scripts/roundtrip_check.mjs --bundle --platform=node --outfile=scripts/.roundtrip.cjs && node scripts/.roundtrip.cjs

import { readFileSync } from 'node:fs';
import { cwlToFlow } from '../src/components/ServiceEditor/lib/cwlToFlow.js';
import { flowToCwl } from '../src/components/ServiceEditor/lib/flowToCwl.js';

const MANIFESTS = [
  '../../../services/test_service/workflow/service_manifest.json',
  '../../../services/edes_service/workflow/service_manifest_cgm.json',
  '../../../services/edes_service/workflow/service_manifest_ogtt3.json',
  '../../../services/edes_service/workflow/service_manifest_ogtt4.json',
];

function deepEqual(a, b, path = '$') {
  if (a === b) return [];
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length !== b.length) return [`${path}: array length ${a.length} != ${b.length}`];
    return a.flatMap((v, i) => deepEqual(v, b[i], `${path}[${i}]`));
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    const diffs = [];
    for (const k of keys) {
      if (!(k in a)) diffs.push(`${path}.${k}: missing in original, present in roundtrip`);
      else if (!(k in b)) diffs.push(`${path}.${k}: present in original, missing in roundtrip`);
      else diffs.push(...deepEqual(a[k], b[k], `${path}.${k}`));
    }
    return diffs;
  }
  return [`${path}: ${JSON.stringify(a)} != ${JSON.stringify(b)}`];
}

let failed = 0;
for (const rel of MANIFESTS) {
  const url = new URL(rel, import.meta.url);
  const original = JSON.parse(readFileSync(url, 'utf-8'));
  const { meta, nodes, edges } = cwlToFlow(original);
  const roundtripped = flowToCwl({ ...meta, version: original.version }, nodes, edges);

  // Editor always emits description/ontology_version_tag defaults; normalize
  const norm = (m) => {
    const c = JSON.parse(JSON.stringify(m));
    if (!c.description) delete c.description;
    if (!c.ontology_version_tag) delete c.ontology_version_tag;
    return c;
  };

  const diffs = deepEqual(norm(original), norm(roundtripped));
  if (diffs.length === 0) {
    console.log(`PASS  ${rel}`);
  } else {
    failed += 1;
    console.log(`FAIL  ${rel}`);
    for (const d of diffs.slice(0, 20)) console.log(`      ${d}`);
  }
}
process.exit(failed ? 1 : 0);
