// Shared formatting + palette helpers for the VVUQ prediction widgets, used by BOTH the
// user prediction-accuracy page and the management cohort-accuracy page. No app coupling.
import { bisector } from 'd3';

// Data-viz palette (hex so SVG strokes resolve; chrome uses CSS tokens).
export const C = { measured: '#119C76', predicted: '#1F6FD0' };
export const MONO = 'var(--font-mono)';

// The consolidated service that produced a method's prediction (the tournament is over services).
export const serviceName = (method) => `edes-${method}`;

export const fmtClock = (min) => {
  const m = Math.max(0, Math.round(min));
  return `${String(Math.floor(m / 60) % 24).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
};
export const num = (v, d = 2) => (v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(d));
export const fmtDay = (iso) => { try { return new Date(iso).toISOString().slice(0, 10); } catch { return iso; } };
export const bisectTime = bisector((d) => d.time).center;
