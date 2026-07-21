import React from 'react';
import { FlaskConical, Activity, SlidersHorizontal, Circle } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

// Run typing is domain-neutral: the backend only distinguishes hypothetical (what-if) from
// real runs (get_user_runs → "simulation" | "auto_trigger"), so these labels must NOT assume a
// domain. A dashboard can still rename them per widget via config.runLabels (see below) — e.g. an
// EDES glucose dashboard may map auto_trigger → "Food log".
const RUN_TYPE_META = {
  auto_trigger: { label: 'Live run',    color: '#22c55e', Icon: Activity },
  simulation:   { label: 'What-if',     color: '#818cf8', Icon: SlidersHorizontal },
  calibration:  { label: 'Calibration', color: '#f97316', Icon: FlaskConical },
};

// Summarises a run's inputs into a short human label for the case card. EDES/meal terms are a
// best-effort branch (they only fire when present); otherwise we fall back to a domain-neutral
// count so a non-EDES run (e.g. a caffeine test) isn't mislabelled with meal semantics.
function summarise(input) {
  if (!input || typeof input !== 'object') return null;
  const parts = [];
  const meal = input['HDT-EDES-MEAL-DOSE'];
  const mealMg = typeof meal === 'object' ? meal?.value : meal;
  if (mealMg != null) parts.push(`${Math.round(mealMg / 1000)} g`);
  const scenario = input['HDT-EDES-SCENARIO'];
  if (typeof scenario === 'string') parts.push(scenario);
  const params = input['HDT-EDES-PARAMS'];
  if (params && typeof params === 'object') {
    const keys = Object.keys(params);
    if (keys.length) parts.push(`${keys.length} custom coef.`);
  }
  if (parts.length) return parts.join(' · ');
  const n = Object.keys(input).length;
  return n ? `${n} input${n !== 1 ? 's' : ''}` : null;
}

// Visual case picker: one card per run (food-log, what-if, calibration). Clicking
// a card shows that run's outputs across the dashboard. Replaces the old plain
// run-history list. The active card (selected run or live result) is highlighted.
export default function RunBrowserPanel({ config: configProp, title }) {
  // `|| {}` (not a param default) so a null config — a widget row with a NULL
  // display_config — can't crash the `config.runType` read below.
  const config = configProp || {};
  const ctx = useDashboardInteraction();
  if (!ctx) return null;

  const { runs, selectedRunId, viewMode, selectRun, liveRunId } = ctx;
  const filterType = config.runType; // optional: restrict to one run_type
  let shown = filterType ? runs.filter(r => r.run_type === filterType) : runs;
  // Calibration cases = runs where coefficients were calculated, i.e. that produced a
  // fitted-params bundle (a `*-PARAMS` output). Run typing only distinguishes
  // simulation/auto_trigger, so detect the bundle in the run's outputs instead.
  if (config.filter === 'calibration') {
    shown = shown.filter(r => r?.outputs && typeof r.outputs === 'object'
      && Object.keys(r.outputs).some(k => k.endsWith('-PARAMS')));
  }
  // Cumulative cases = runs that produced a meal-stacked cumulative series (a *CUMULATIVE*
  // output) — a real food-log `accumulate` run OR a hypothetical what-if. Output-based like the
  // calibration filter, so both real (auto_trigger) and what-if (simulation) runs appear,
  // distinguished by run_type colour via RUN_TYPE_META.
  if (config.filter === 'cumulative') {
    shown = shown.filter(r => r?.outputs && typeof r.outputs === 'object'
      && Object.keys(r.outputs).some(k => k.includes('CUMULATIVE')));
  }

  return (
    <WidgetBase title={title ?? 'Cases'} fit="contain">
      {shown.length === 0 ? (
        <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>No runs yet.</span>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
          {shown.map(r => {
            const meta = RUN_TYPE_META[r.run_type] ?? { label: r.run_type, color: '#94a3b8', Icon: Circle };
            const { Icon } = meta;
            // Optional per-dashboard rename: config.runLabels = { auto_trigger: 'Food log', ... }
            const label = config.runLabels?.[r.run_type] ?? meta.label;
            const noop = !!r.noop;               // COMPLETED but zero steps ran (prerequisites unmet)
            const completed = r.status === 'COMPLETED' && !noop;
            const isActive = viewMode === 'history' && r.run_id === selectedRunId;
            const summary = summarise(r.input_payload);
            return (
              <button
                key={r.run_id}
                onClick={() => completed && selectRun(r.run_id)}
                disabled={!completed}
                style={{
                  textAlign: 'left', display: 'flex', flexDirection: 'column', gap: '0.2rem',
                  padding: '0.5rem 0.6rem', borderRadius: 8, cursor: completed ? 'pointer' : 'default',
                  background: isActive ? 'rgba(34,197,94,0.12)' : 'var(--surface-2)',
                  border: `1px solid ${isActive ? 'rgba(34,197,94,0.4)' : 'var(--surface-2)'}`,
                  opacity: completed ? 1 : 0.5, color: 'inherit', fontFamily: 'inherit',
                }}
              >
                <span style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                  <Icon size={13} color={meta.color} />
                  <span style={{ fontSize: '0.76rem', fontWeight: 600, color: meta.color }}>{label}</span>
                  {noop && <span style={{ fontSize: '0.68rem', color: '#f59e0b', marginLeft: 'auto' }}>no steps ran</span>}
                  {!completed && !noop && <span style={{ fontSize: '0.68rem', color: '#ef4444', marginLeft: 'auto' }}>{r.status}</span>}
                </span>
                {summary && <span style={{ fontSize: '0.74rem', opacity: 0.8 }}>{summary}</span>}
                <span style={{ fontSize: '0.68rem', opacity: 0.45 }}>
                  {r.run_at ? new Date(r.run_at).toLocaleString() : '—'}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {viewMode === 'live' && liveRunId && (
        <div style={{ marginTop: '0.5rem', fontSize: '0.72rem', color: 'var(--primary-color)', flexShrink: 0 }}>
          Showing latest run · {liveRunId}
        </div>
      )}
    </WidgetBase>
  );
}
