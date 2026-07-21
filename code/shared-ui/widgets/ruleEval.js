// Pure evaluator for widget_rule conditional styling — the ontology-bound body-map restyle.
//
// A widget_rule (data_architecture.tex §4) names a SOURCE observable (∈ vw_observable), a TARGET
// structural_term (whose render_key is the SVG group id the body map resolves), a condition, a
// visual_state, and a priority. This module resolves — for one run's outputs at one playback time —
// which render targets get which visual_state. Per target it is ascending-priority, FIRST MATCH
// WINS (the lowest priority number among matching rules), matching the deterministic ordering the
// UNIQUE(widget_id, priority) constraint gives on the backend.
//
// Kept pure (no DOM, no React) so it is unit-testable in Node; BodyMapLayer applies the returned
// styles to the SVG imperatively.
import { interpolateAt } from './interpolate.js';

// Resolve the current scalar value / presence of a source observable from a run's outputs.
// runOutputs[termCode] may be a timeseries ({timestamps_min, values}), a bare number, a wrapped
// scalar ({v} / {value}), or a boolean observable ({present, ...}).
export function sourceValueAt(runOutputs, termCode, currentTime) {
  const data = runOutputs?.[termCode];
  if (data == null) return { value: undefined, present: false };
  if (typeof data === 'number') return { value: data, present: true };
  if (Array.isArray(data)) return { value: undefined, present: false };
  if (typeof data === 'object') {
    if (Array.isArray(data.timestamps_min) && Array.isArray(data.values)) {
      return { value: interpolateAt(data.timestamps_min, data.values, currentTime), present: true };
    }
    if (typeof data.v === 'number') return { value: data.v, present: true };
    if (typeof data.value === 'number') return { value: data.value, present: true };
    if (typeof data.present === 'boolean') return { value: undefined, present: data.present };
  }
  return { value: undefined, present: false };
}

// Does one condition match the resolved source? Grammar (small + explicit):
//   {always: true}                          — always (a base placement rule)
//   {present: true}                         — a BOOLEAN observable is present
//   {op: ">="|">"|"<="|"<"|"==", value: N}  — numeric comparison on the current value
export function conditionMatches(condition, resolved) {
  if (!condition || typeof condition !== 'object') return false;
  if (condition.always === true) return true;
  if (condition.present === true) return resolved.present === true;
  if (typeof condition.op === 'string' && typeof condition.value === 'number') {
    const v = resolved.value;
    if (typeof v !== 'number' || Number.isNaN(v)) return false;
    switch (condition.op) {
      case '>=': return v >= condition.value;
      case '>':  return v > condition.value;
      case '<=': return v <= condition.value;
      case '<':  return v < condition.value;
      case '==': return v === condition.value;
      default:   return false;
    }
  }
  return false;
}

// The render target key a rule points at: the structural_term's render_key. Served as
// target_render_key; target_term_code held it before the serve refinement, kept as a fallback.
export function ruleRenderKey(rule) {
  return rule?.target_render_key ?? rule?.target_term_code ?? null;
}

// Evaluate all of a widget's rules for one run at one playback time.
// Returns a Map<renderKey, visual_state>; per target the matching rule with the LOWEST priority
// wins (ascending "first match wins"). Rules whose condition does not match contribute nothing.
export function evaluateRules(rules, runOutputs, currentTime) {
  const winners = new Map(); // renderKey -> { priority, visual_state }
  if (!Array.isArray(rules)) return new Map();
  for (const rule of rules) {
    const key = ruleRenderKey(rule);
    if (!key) continue;
    const resolved = sourceValueAt(runOutputs, rule.source_term_code, currentTime);
    if (!conditionMatches(rule.condition, resolved)) continue;
    const priority = typeof rule.priority === 'number' ? rule.priority : 0;
    const current = winners.get(key);
    if (!current || priority < current.priority) {
      winners.set(key, { priority, visual_state: rule.visual_state || {} });
    }
  }
  const out = new Map();
  for (const [key, w] of winners) out.set(key, w.visual_state);
  return out;
}
