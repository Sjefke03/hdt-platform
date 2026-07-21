import React, { useEffect, useState } from 'react';
import { Activity, Loader, Plus, Trash2 } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

// The cumulative predictor's meal-sequence input term. Its value is an event list
// {meals:[{clock_min,dose}], now_min} (NOT a sampled curve), declared TIME_SERIES in
// the ontology; the input registry passes the {meals} shape through verbatim.
const MEAL_SEQUENCE_CODE = 'HDT-EDES-MEAL-SEQUENCE';

// A plausible hypothetical day as a starting point (clock minutes since midnight,
// carbohydrate grams). Edited freely for a what-if.
const DEFAULT_MEALS = [
  { time: 0,   grams: 60 },   // 08:00-ish breakfast
  { time: 240, grams: 75 },   // ~lunch (+4 h)
  { time: 480, grams: 50 },   // ~dinner (+8 h)
];

// Cumulative-food what-if: enter a HYPOTHETICAL day's meal sequence (each meal a
// clock time + carbohydrate grams) and a horizon, reuse the EXISTING fitted params
// (no recalibration), and run the consolidated service's `accumulate` step to see the
// ALTERNATIVE cumulative-glucose curve. The run is hypothetical/ephemeral — a manual
// /executable/run is `is_hypothetical` and never tagged cumulative, so it never writes a
// prediction row, never re-scores the tournament, and the verified accumulated series
// is untouched. Each different food series is its own what-if case.
//
// Model contract is honoured generically: the edited sequence is written into the
// shared draft and passed through verbatim by the input registry
// (HDT-EDES-MEAL-SEQUENCE → {meals:[{clock_min,dose}], now_min}); the params bundle is
// merged from the user's calibration by buildInputs (the CONCEPT params input).
export default function MealSequencePanel({ config = {}, title }) {
  const ctx = useDashboardInteraction();
  const { serviceTerms, setDraftField, running, runScenario } = ctx || {};

  const [meals, setMeals] = useState(config.defaults?.meals ?? DEFAULT_MEALS);
  const [horizon, setHorizon] = useState(config.defaults?.now_min ?? 600);

  // Mirror the editable meal list into the shared draft so runScenario serializes it.
  // Done in an effect (not inside a setState updater) so we never update a sibling
  // while rendering this one. dose is in grams (the model converts g→mg); clock_min
  // is minutes-since-midnight; now_min is the simulated horizon.
  useEffect(() => {
    if (!serviceTerms?.length || !setDraftField) return;
    setDraftField(MEAL_SEQUENCE_CODE, {
      meals: meals.map(m => ({ clock_min: Number(m.time) || 0, dose: Number(m.grams) || 0 })),
      now_min: Number(horizon) || 0,
    });
  }, [meals, horizon, serviceTerms?.length]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!ctx) return null;

  const setCell = (idx, key, val) =>
    setMeals(ms => ms.map((m, i) => (i === idx ? { ...m, [key]: val } : m)));
  const addMeal = () =>
    setMeals(ms => [...ms, { time: (ms.length ? Number(ms[ms.length - 1].time) + 240 : 0), grams: '' }]);
  const removeMeal = idx => setMeals(ms => ms.filter((_, i) => i !== idx));

  const cell = { background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 6, padding: '0.25rem 0.4rem', color: 'inherit', fontSize: '0.82rem', width: '100%' };
  const th = { fontSize: '0.72rem', fontWeight: 600, color: 'var(--text-muted-light)', textAlign: 'left', padding: '0 0.3rem 0.3rem' };

  return (
    <WidgetBase title={title ?? 'Food What-If'} fit="contain">
      {!serviceTerms?.length ? (
        <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>Loading inputs…</span>
      ) : (
        <form onSubmit={e => { e.preventDefault(); runScenario(); }}
          style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
          <span style={{ fontSize: '0.72rem', color: 'var(--text-muted-light)' }}>
            Hypothetical day — reuses your fitted parameters, never changes your saved results.
          </span>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={th}>Meal time (min)</th>
                <th style={th}>Carbs (g)</th>
                <th style={{ ...th, width: 28 }} />
              </tr>
            </thead>
            <tbody>
              {meals.map((m, idx) => (
                <tr key={idx}>
                  <td style={{ padding: '0.15rem 0.3rem' }}>
                    <input type="number" step="5" value={m.time} onChange={e => setCell(idx, 'time', e.target.value)} style={cell} />
                  </td>
                  <td style={{ padding: '0.15rem 0.3rem' }}>
                    <input type="number" step="1" value={m.grams} onChange={e => setCell(idx, 'grams', e.target.value)} style={cell} />
                  </td>
                  <td style={{ padding: '0.15rem 0.3rem', textAlign: 'center' }}>
                    <button type="button" onClick={() => removeMeal(idx)} title="Remove meal"
                      className="btn btn-glass" style={{ padding: '0.15rem 0.3rem' }} disabled={meals.length <= 1}>
                      <Trash2 size={12} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <button type="button" onClick={addMeal} className="btn btn-glass"
            style={{ alignSelf: 'flex-start', display: 'inline-flex', alignItems: 'center', gap: '0.3rem', fontSize: '0.74rem', padding: '0.2rem 0.5rem' }}>
            <Plus size={12} /> Add meal
          </button>

          <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.8rem' }}>
            <span style={{ opacity: 0.7 }}>Horizon (min)</span>
            <input type="number" step="30" min="0" value={horizon} onChange={e => setHorizon(e.target.value)}
              style={{ ...cell, width: 90 }} />
          </label>

          <button type="submit" disabled={running} className="btn"
            style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '0.5rem', background: 'var(--primary-color)', color: '#fff', padding: '0.55rem 1.1rem', borderRadius: 8, border: 'none', cursor: running ? 'not-allowed' : 'pointer', opacity: running ? 0.6 : 1, marginTop: 'auto' }}>
            {running
              ? <><Loader size={15} style={{ animation: 'spin 1s linear infinite' }} /> Simulating…</>
              : <><Activity size={15} /> Run what-if</>}
          </button>
        </form>
      )}
    </WidgetBase>
  );
}
