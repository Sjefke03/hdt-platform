import React, { useEffect, useRef } from 'react';
import { Activity, Loader } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { INPUT_REGISTRY, RENDERABLE_INPUT_TYPES } from './inputRegistry';
import { ConceptFields } from './CoefficientControlPanel';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

// Generic scenario runner: renders one control per declared INPUT term of the
// service (driven by the term's data_type + attributes) and submits ONE run built
// from all of them. No model-specific term codes live here — the ontology is the
// contract. CONCEPT inputs (the parameter bundle) are rendered inline as
// coefficient sliders, so meal inputs and coefficient exploration are a single
// panel changing a single run.
export default function ScenarioRunnerPanel({ config: configProp, title }) {
  // `|| {}` (not a param default) so a null config — a widget row with a NULL
  // display_config — can't crash the effect's `config.defaults` read.
  const config = configProp || {};
  const ctx = useDashboardInteraction();
  const seeded = useRef(false);

  // Seed presentation defaults (from widget display_config / term attributes)
  // into the shared draft once the terms are known.
  useEffect(() => {
    if (!ctx || seeded.current || !ctx.serviceTerms.length) return;
    const defaults = config.defaults || {};
    const patch = {};
    for (const t of ctx.serviceTerms) {
      if (t.io_type === 'INPUT' && ctx.draft[t.code] === undefined) {
        const d = defaults[t.code] ?? t.attributes?.default;
        if (d !== undefined) patch[t.code] = d;
      }
    }
    if (Object.keys(patch).length) ctx.patchDraft(patch);
    seeded.current = true;
  }, [ctx, config.defaults]);

  if (!ctx) return null;
  const { serviceTerms, draft, setDraftField, running, runScenario } = ctx;

  // Scalar/series/categorical/boolean inputs get a registry control; CONCEPT
  // parameter bundles get inline coefficient sliders — all in this one panel.
  const inputs = serviceTerms.filter(
    t => t.io_type === 'INPUT'
      && (RENDERABLE_INPUT_TYPES.includes(t.data_type) || t.data_type === 'CONCEPT'),
  );

  return (
    <WidgetBase title={title ?? 'Run a Scenario'} fit="contain">
      {!serviceTerms.length ? (
        <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>Loading inputs…</span>
      ) : (
        <form onSubmit={e => { e.preventDefault(); runScenario(); }}
          style={{ display: 'flex', flexDirection: 'column', gap: '0.7rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
          {inputs.map(t => {
            if (t.data_type === 'CONCEPT') {
              return (
                <div key={t.code} style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem', borderTop: '1px solid var(--border-faint)', paddingTop: '0.5rem' }}>
                  <span style={{ fontSize: '0.74rem', fontWeight: 600, color: 'var(--text-muted-light)' }}>
                    Coefficients
                  </span>
                  <ConceptFields term={t} config={config} ctx={ctx} />
                </div>
              );
            }
            const Control = INPUT_REGISTRY[t.data_type]?.Control;
            if (!Control) return null;
            return (
              <Control
                key={t.code}
                term={t}
                value={draft[t.code] ?? ''}
                onChange={v => setDraftField(t.code, v)}
              />
            );
          })}

          <button type="submit" disabled={running} className="btn"
            style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '0.5rem', background: 'var(--primary-color)', color: '#fff', padding: '0.6rem 1.25rem', borderRadius: '8px', border: 'none', cursor: running ? 'not-allowed' : 'pointer', opacity: running ? 0.6 : 1, marginTop: 'auto' }}>
            {running
              ? <><Loader size={15} style={{ animation: 'spin 1s linear infinite' }} /> Simulating…</>
              : <><Activity size={15} /> Predict Response</>}
          </button>
        </form>
      )}
    </WidgetBase>
  );
}
