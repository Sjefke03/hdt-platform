// Predicted-vs-measured overlay — the measured ground truth and a service's predicted
// curve on one chart, with a snapping tooltip. The predicted line is broken per meal episode
// (each episode is a separate forecast); the measured line stays continuous (one tied stream).
// Points are coalesced onto a coarse grid. Pure: it
// takes one `overlay` object ({ measured, predicted, score, measured_term, ... }) and renders it.
//   xMode='clock'  → x = time-of-day (the per-day user view).
//   xMode='index'  → x = sample order (the cohort drill-down, whose frozen series are
//                    pooled across days on a disjoint axis — index avoids stride gaps).
// When the overlay carries `predicted_segments` (the per-CALENDAR-DAY user view), those
// explicit episodes are drawn instead of gap-splitting a flat series: each meal-episode is
// already laid on the day clock, so one day's meals all sit on one chart (measured tied,
// predicted broken per meal) — no time-gap heuristic needed.
import React, { useMemo } from 'react';
import {
  ComposedChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from 'recharts';
import { C, MONO, fmtClock, bisectTime } from './predictionFormat.js';

// A gap larger than this (minutes) starts a new episode SEGMENT: comfortably above any
// within-episode span / CGM dropout, far below the 1e6 stride the pooled series concatenates
// episodes on. Below this, a single-episode view stays one continuous segment.
const SEG_GAP_MIN = 720;
// Coalesce points onto this coarse grid (average per bin) — smooths jaggedness + thins density.
const BIN_MIN = 10;

// Merge measured + predicted, split into episode SEGMENTS at large time gaps, and coalesce each
// segment onto a coarse grid. PREDICTED is keyed per segment (`p{seg}`) so its line breaks BETWEEN
// episodes (each forecast has a start/end — no fake vertical drop connectors) while staying smooth
// WITHIN one. MEASURED is a continuous ground-truth stream, so it lives only on the generic
// `measured` key and is drawn as ONE line tied across every episode. Generic `pred`/`measured` also
// feed the (unchanged) tooltip. Returns { rows, segCount }.
export function buildOverlayRows(overlay) {
  if (!overlay) return { rows: [], segCount: 0 };
  // Calendar-day view: the backend supplies explicit per-episode predicted segments already on
  // the day clock. Draw each as its own broken line over the day's ONE tied measured stream.
  if (overlay.predicted_segments) return buildDayRows(overlay);
  const map = new Map();
  const add = (series, key) => (series?.timestamps_min || []).forEach((t, i) => {
    const e = map.get(t) || { time: t }; e[key] = series.values[i]; map.set(t, e);
  });
  add(overlay.measured, 'measured');
  add(overlay.predicted, 'pred');
  const merged = [...map.values()].sort((a, b) => a.time - b.time);
  if (!merged.length) return { rows: [], segCount: 0 };

  // Split into episode segments at large time gaps (the pooled cohort series concatenates episodes
  // on a disjoint stride; the single-episode user view has no such gap → one segment → no break).
  const segments = [];
  let cur = [merged[0]];
  for (let i = 1; i < merged.length; i++) {
    if (merged[i].time - merged[i - 1].time > SEG_GAP_MIN) { segments.push(cur); cur = []; }
    cur.push(merged[i]);
  }
  segments.push(cur);

  const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  const rows = [];
  segments.forEach((seg, s) => {
    if (s > 0) rows.push({});   // all-null spacer → a small visual gap between episodes
    const t0 = seg[0].time;
    const bins = new Map();
    for (const e of seg) {
      const b = Math.floor((e.time - t0) / BIN_MIN);
      const acc = bins.get(b) || { t: [], p: [], m: [] };
      acc.t.push(e.time);
      if (e.pred != null) acc.p.push(e.pred);
      if (e.measured != null) acc.m.push(e.measured);
      bins.set(b, acc);
    }
    [...bins.keys()].sort((a, b) => a - b).forEach((b) => {
      const acc = bins.get(b);
      const row = { time: mean(acc.t) };
      if (acc.p.length) { row.pred = mean(acc.p); row['p' + s] = row.pred; }  // p{seg}: predicted breaks per episode
      if (acc.m.length) { row.measured = mean(acc.m); }                       // generic measured: ONE tied line
      rows.push(row);
    });
  });
  rows.forEach((e, i) => { e.idx = i; });
  return { rows, segCount: segments.length };
}

// Calendar-day builder: measured (one whole-day stream) + N explicit episode segments, all
// pre-laid on the day clock (minutes since midnight). Bin every point onto a shared coarse grid
// (average per bin): measured → the generic `measured` key (ONE tied line, connectNulls bridges
// fasting gaps + dropout), each episode → its own `p{seg}` key (broken per meal) plus a generic
// `pred` for the snapping tooltip. Episodes are fasting-separated (non-overlapping on the clock),
// so a bin rarely holds two episodes. Returns { rows, segCount } — same shape the renderer maps.
function buildDayRows(overlay) {
  const segs = overlay.predicted_segments || [];
  const measured = overlay.measured || { timestamps_min: [], values: [] };
  const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  const bins = new Map();   // binIndex → { t:[], m:[], p:{segIdx:[]} }
  const put = (t, kind, v, si) => {
    if (t == null || v == null) return;
    const b = Math.round(t / BIN_MIN);
    const acc = bins.get(b) || { t: [], m: [], p: {} };
    acc.t.push(t);
    if (kind === 'm') acc.m.push(v);
    else (acc.p[si] = acc.p[si] || []).push(v);
    bins.set(b, acc);
  };
  (measured.timestamps_min || []).forEach((t, i) => put(t, 'm', (measured.values || [])[i]));
  segs.forEach((seg, si) =>
    (seg.timestamps_min || []).forEach((t, i) => put(t, 'p', (seg.values || [])[i], si)));
  const rows = [...bins.keys()].sort((a, b) => a - b).map((b) => {
    const acc = bins.get(b);
    const row = { time: mean(acc.t) };
    if (acc.m.length) row.measured = mean(acc.m);
    let lastP = null;
    Object.keys(acc.p).forEach((si) => { const v = mean(acc.p[si]); row['p' + si] = v; lastP = v; });
    if (lastP != null) row.pred = lastP;   // generic value drives the tooltip readout
    return row;
  });
  rows.forEach((e, i) => { e.idx = i; });
  return { rows, segCount: segs.length };
}

// d3-bisector tooltip: snaps to the NEAREST data point, stable layout (no flicker).
function ChartTooltip({ active, label, rows, unit, xKey }) {
  if (!active || label == null || !rows?.length) return null;
  const i = xKey === 'idx'
    ? Math.max(0, Math.min(rows.length - 1, Math.round(label)))
    : Math.max(0, Math.min(rows.length - 1, bisectTime(rows, label)));
  const d = rows[i];
  if (!d) return null;
  const Row = ({ c, name, v, dash }) => (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 18, alignItems: 'center' }}>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, color: 'var(--fg-muted)' }}>
        <span style={{ width: 12, height: 0, borderTop: `3px ${dash ? 'dashed' : 'solid'} ${c}` }} />{name}
      </span>
      <span style={{ fontFamily: MONO, color: 'var(--fg)' }}>{v == null ? '—' : `${v.toFixed(2)} ${unit}`}</span>
    </div>
  );
  return (
    <div style={{ background: 'var(--surface)', border: '1px solid var(--border-strong)', borderRadius: 'var(--radius-md)', boxShadow: 'var(--shadow-md)', padding: '0.55rem 0.75rem', fontSize: 12, minWidth: 184 }}>
      <div style={{ fontFamily: MONO, color: 'var(--fg-subtle)', marginBottom: 5 }}>
        {xKey === 'idx' ? `sample ${d.idx + 1}` : fmtClock(d.time)}
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
        <Row c={C.measured} name="Measured" v={d.measured} />
        <Row c={C.predicted} name="Predicted" v={d.pred} />
      </div>
    </div>
  );
}

export default function PredictionOverlayPanel({ overlay, unit = '', xMode = 'clock', height = 380 }) {
  const { rows, segCount } = useMemo(() => buildOverlayRows(overlay), [overlay]);
  if (!overlay) return null;
  const xKey = xMode === 'index' ? 'idx' : 'time';
  const xTickFmt = xMode === 'index' ? (v) => String(Math.round(v) + 1) : fmtClock;
  const xLabel = xMode === 'index' ? 'measurement #' : 'time of day';
  return (
      <div style={{ width: '100%', height, minWidth: 0 }}>
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <ComposedChart data={rows} margin={{ top: 10, right: 18, left: 0, bottom: 16 }}>
            <CartesianGrid stroke="var(--border)" />
            <XAxis type="number" dataKey={xKey} domain={['dataMin', 'dataMax']} tickCount={9}
              tick={{ fill: 'var(--fg-subtle)', fontSize: 11, fontFamily: MONO }} tickFormatter={xTickFmt}
              axisLine={{ stroke: 'var(--border-strong)' }} tickLine={false}
              label={{ value: xLabel, position: 'insideBottom', offset: -8, fill: 'var(--fg-faint)', fontSize: 10 }} />
            <YAxis domain={['auto', 'auto']} width={46}
              tick={{ fill: 'var(--fg-subtle)', fontSize: 11, fontFamily: MONO }}
              axisLine={{ stroke: 'var(--border-strong)' }} tickLine={false}
              tickFormatter={v => Number(v.toFixed(1))}
              label={{ value: unit, angle: -90, position: 'insideLeft', fill: 'var(--fg-faint)', fontSize: 10 }} />
            <Tooltip isAnimationActive={false}
              cursor={{ stroke: 'var(--border-strong)', strokeWidth: 1, strokeDasharray: '4 3' }}
              content={(p) => <ChartTooltip {...p} rows={rows} unit={unit} xKey={xKey} />} />
            {/* Measured is ONE continuous stream — a single line tied across all episodes
                (connectNulls bridges the between-episode spacers + any CGM dropout). */}
            <Line key="measured" type="monotone" dataKey="measured" stroke={C.measured}
              strokeWidth={2.5} dot={false} connectNulls isAnimationActive={false} />
            {/* Predicted is per-episode — one broken trace per forecast (no cross-episode connector). */}
            {Array.from({ length: segCount }).map((_, k) => (
              <Line key={'p' + k} type="monotone" dataKey={'p' + k} stroke={C.predicted}
                strokeWidth={2.5} dot={false} connectNulls isAnimationActive={false} />
            ))}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
  );
}
