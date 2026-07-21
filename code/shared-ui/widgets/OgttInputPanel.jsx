import React, { useEffect, useRef, useState } from 'react';
import { Activity, Loader, Plus, Trash2 } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

const API_BASE = import.meta.env.VITE_API_URL || '';

// A standard 4-point OGTT as a sensible starting curve (overwritten by the most
// recent real test when one exists).
const DEFAULT_ROWS = [
  { t: 0,   g: 5.4, i: 7.9 },
  { t: 30,  g: 8.6, i: 64.8 },
  { t: 60,  g: 8.5, i: 79.6 },
  { t: 120, g: 6.6, i: 68.7 },
];

// Calibration input: an editable OGTT (or CGM) curve — one row per timepoint with
// glucose (+ insulin for OGTT) — plus body weight. Pre-fills from the user's most
// recent real test, lets them add/remove rows for a what-if, and runs the
// calibration as a hypothetical. The model contract is honoured generically:
// the edited curve is written into the shared draft and serialized by the input
// registry (14749-6 / 20448-7 → {timestamps_min, values}, 29463-7 → {value}).
export default function OgttInputPanel({ config = {}, title }) {
  const ctx = useDashboardInteraction();
  const { serviceTerms, patchDraft, running, runScenario, userId } = ctx;

  const hasInsulin = serviceTerms.some(t => t.io_type === 'INPUT' && t.code === '20448-7');
  const hasWeight  = serviceTerms.some(t => t.io_type === 'INPUT' && t.code === '29463-7');

  const [rows, setRows] = useState(DEFAULT_ROWS);
  const [bodyWeight, setBodyWeight] = useState(config.defaults?.['29463-7'] ?? 75);
  const seeded = useRef(false);

  // Mirror the editable table into the shared draft so runScenario serializes it.
  // Done in an effect (NOT inside a setState updater) so we never update a sibling
  // component while rendering this one; timestamps are NaN-guarded like the values.
  useEffect(() => {
    if (!serviceTerms.length) return;
    const ts = rows.map(r => Number(r.t) || 0);
    const patch = { '14749-6': { timestamps_min: ts, values: rows.map(r => Number(r.g) || 0) } };
    if (hasInsulin) patch['20448-7'] = { timestamps_min: ts, values: rows.map(r => Number(r.i) || 0) };
    if (hasWeight)  patch['29463-7'] = Number(bodyWeight) || 0;
    patchDraft(patch);
  }, [rows, bodyWeight, hasInsulin, hasWeight, serviceTerms.length]); // eslint-disable-line react-hooks/exhaustive-deps

  // Pre-fill the table from the latest real OGTT group (the draft sync above then
  // follows automatically); body weight is left to the user's own field.
  useEffect(() => {
    if (seeded.current || !serviceTerms.length) return;
    seeded.current = true;
    fetch(`${API_BASE}/api/user/observation-group/latest?user_id=${encodeURIComponent(userId)}&group_type=OGTT`)
      .then(r => r.json())
      .then(d => {
        const s = d?.series || {};
        const g = s['14749-6'];
        const ins = s['20448-7'];
        if (g && Array.isArray(g.timestamps_min) && Array.isArray(g.values) && g.values.length) {
          setRows(g.timestamps_min.map((t, idx) => ({
            t: Math.round(t),
            g: g.values[idx],
            i: ins?.values?.[idx] ?? '',
          })));
        }
      })
      .catch(() => {});
  }, [serviceTerms.length]); // eslint-disable-line react-hooks/exhaustive-deps

  const setCell = (idx, key, val) =>
    setRows(rs => rs.map((r, i) => (i === idx ? { ...r, [key]: val } : r)));
  const addRow = () =>
    setRows(rs => [...rs, { t: (rs.length ? Number(rs[rs.length - 1].t) + 30 : 0), g: '', i: '' }]);
  const removeRow = idx => setRows(rs => rs.filter((_, i) => i !== idx));
  const setWeight = v => setBodyWeight(v);

  const cell = { background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 6, padding: '0.25rem 0.4rem', color: 'inherit', fontSize: '0.82rem', width: '100%' };
  const th = { fontSize: '0.72rem', fontWeight: 600, color: 'var(--text-muted-light)', textAlign: 'left', padding: '0 0.3rem 0.3rem' };

  return (
    <WidgetBase title={title ?? 'OGTT Input'} fit="contain">
      {!serviceTerms.length ? (
        <span style={{ opacity: 0.5, fontSize: '0.82rem' }}>Loading inputs…</span>
      ) : (
        <form onSubmit={e => { e.preventDefault(); runScenario(); }}
          style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={th}>t (min)</th>
                <th style={th}>Glucose (mmol/L)</th>
                {hasInsulin && <th style={th}>Insulin (mU/L)</th>}
                <th style={{ ...th, width: 28 }} />
              </tr>
            </thead>
            <tbody>
              {rows.map((r, idx) => (
                <tr key={idx}>
                  <td style={{ padding: '0.15rem 0.3rem' }}>
                    <input type="number" step="1" value={r.t} onChange={e => setCell(idx, 't', e.target.value)} style={cell} />
                  </td>
                  <td style={{ padding: '0.15rem 0.3rem' }}>
                    <input type="number" step="0.1" value={r.g} onChange={e => setCell(idx, 'g', e.target.value)} style={cell} />
                  </td>
                  {hasInsulin && (
                    <td style={{ padding: '0.15rem 0.3rem' }}>
                      <input type="number" step="0.1" value={r.i} onChange={e => setCell(idx, 'i', e.target.value)} style={cell} />
                    </td>
                  )}
                  <td style={{ padding: '0.15rem 0.3rem', textAlign: 'center' }}>
                    <button type="button" onClick={() => removeRow(idx)} title="Remove timepoint"
                      className="btn btn-glass" style={{ padding: '0.15rem 0.3rem' }} disabled={rows.length <= 1}>
                      <Trash2 size={12} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <button type="button" onClick={addRow} className="btn btn-glass"
            style={{ alignSelf: 'flex-start', display: 'inline-flex', alignItems: 'center', gap: '0.3rem', fontSize: '0.74rem', padding: '0.2rem 0.5rem' }}>
            <Plus size={12} /> Add timepoint
          </button>

          {hasWeight && (
            <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.5rem', fontSize: '0.8rem' }}>
              <span style={{ opacity: 0.7 }}>Body weight (kg)</span>
              <input type="number" step="0.5" value={bodyWeight} onChange={e => setWeight(e.target.value)}
                style={{ ...cell, width: 90 }} />
            </label>
          )}

          <button type="submit" disabled={running} className="btn"
            style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '0.5rem', background: 'var(--primary-color)', color: '#fff', padding: '0.55rem 1.1rem', borderRadius: 8, border: 'none', cursor: running ? 'not-allowed' : 'pointer', opacity: running ? 0.6 : 1, marginTop: 'auto' }}>
            {running
              ? <><Loader size={15} style={{ animation: 'spin 1s linear infinite' }} /> Calibrating…</>
              : <><Activity size={15} /> Calibrate (what-if)</>}
          </button>
        </form>
      )}
    </WidgetBase>
  );
}
