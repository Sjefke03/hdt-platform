import React, { useState } from 'react';
import { Utensils, Loader } from 'lucide-react';
import WidgetBase from './WidgetBase';
import { StateMessage } from '../primitives.jsx';
import { useWidgetInteraction as useDashboardInteraction } from './interactionContext';

const API_BASE = import.meta.env.VITE_API_URL || '';

const inputStyle = {
  background: 'var(--surface-2)', border: '1px solid var(--border)',
  borderRadius: '7px', padding: '0.4rem 0.65rem', color: 'inherit', fontSize: '0.85rem', width: '100%',
};

// Embeds the food-log form as a dashboard widget. Posts /api/user/foodlog; if the
// submission auto-triggers a simulation, the new run is refreshed into the case
// picker so its outputs can be viewed in place.
export default function FoodLogPanel({ config = {}, title }) {
  const ctx = useDashboardInteraction();
  const userId = ctx?.userId ?? 'user-001';
  // Which model-intake term a logged meal feeds is a dashboard config choice
  // (display_config.doseTermCode), not baked into the widget or the backend.
  const doseTermCode = config.doseTermCode || null;

  const [form, setForm] = useState({ name: '', grams: '', meal_type: '', meal_time: '' });
  const [submitting, setSubmitting] = useState(false);
  const [status, setStatus] = useState(null);

  function setField(k, v) { setForm(f => ({ ...f, [k]: v })); }

  async function handleSubmit(e) {
    e.preventDefault();
    setSubmitting(true);
    setStatus(null);
    try {
      const res = await fetch(`${API_BASE}/api/user/foodlog`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: userId,
          name: form.name,
          grams: parseFloat(form.grams) || 0,
          meal_type: form.meal_type,
          meal_time: form.meal_time,
          dose_term_code: doseTermCode,
        }),
      });
      const data = await res.json();
      if (data.status === 'ok') {
        setStatus({ type: 'success', msg: data.triggered ? 'Logged — simulation triggered.' : 'Food log saved.' });
        setForm({ name: '', grams: '', meal_type: '', meal_time: '' });
        ctx?.refreshRuns?.();
      } else {
        setStatus({ type: 'error', msg: data.error || 'Submit failed.' });
      }
    } catch {
      setStatus({ type: 'error', msg: 'Network error.' });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <WidgetBase title={title ?? 'Log a Meal'} fit="contain">
      <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', flex: 1, minHeight: 0, overflowY: 'auto' }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', fontSize: '0.8rem', opacity: 0.85 }}>
          Food name
          <input type="text" value={form.name} onChange={e => setField('name', e.target.value)}
            placeholder="e.g. Oatmeal" required style={inputStyle} />
        </label>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.5rem' }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', fontSize: '0.8rem', opacity: 0.85 }}>
            Carbs (g)
            <input type="number" min="0" step="0.1" value={form.grams} onChange={e => setField('grams', e.target.value)}
              placeholder="45" required style={inputStyle} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', fontSize: '0.8rem', opacity: 0.85 }}>
            Meal type
            <select value={form.meal_type} onChange={e => setField('meal_type', e.target.value)} style={inputStyle}>
              <option value="">— select —</option>
              <option value="breakfast">Breakfast</option>
              <option value="lunch">Lunch</option>
              <option value="dinner">Dinner</option>
              <option value="snack">Snack</option>
            </select>
          </label>
        </div>
        <label style={{ display: 'flex', flexDirection: 'column', gap: '0.25rem', fontSize: '0.8rem', opacity: 0.85 }}>
          Meal time
          <input type="datetime-local" value={form.meal_time} onChange={e => setField('meal_time', e.target.value)} style={inputStyle} />
        </label>

        {status && <StateMessage state={status.type} message={status.msg} />}

        <button type="submit" disabled={submitting} className="btn"
          style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '0.5rem', background: 'var(--primary-color)', color: '#fff', padding: '0.55rem 1rem', borderRadius: '8px', border: 'none', cursor: submitting ? 'not-allowed' : 'pointer', opacity: submitting ? 0.6 : 1, marginTop: 'auto' }}>
          {submitting
            ? <><Loader size={14} style={{ animation: 'spin 1s linear infinite' }} /> Saving…</>
            : <><Utensils size={14} /> Log Meal</>}
        </button>
      </form>
    </WidgetBase>
  );
}
