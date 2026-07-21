import React, { useMemo } from 'react';
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceLine, ReferenceArea,
} from 'recharts';
import WidgetBase from './WidgetBase';
import { resolveDisplayColor } from './displayColor';
import { interpolateAt } from './interpolate.js';

function CursorDot({ cx, cy, payload, timestamps, currentTime, displayColor }) {
  if (cx == null || cy == null || !timestamps) return null;
  const nearestIdx = timestamps.reduce(
    (best, ts, i) => Math.abs(ts - currentTime) < Math.abs(timestamps[best] - currentTime) ? i : best, 0
  );
  const nearestT = parseFloat(timestamps[nearestIdx].toFixed(2));
  if (Math.abs((payload?.time ?? -999) - nearestT) > 2) return null;
  return <circle cx={cx} cy={cy} r={6} fill={displayColor} stroke="var(--surface)" strokeWidth={2.5} />;
}

/**
 * TimeSeriesPanel — renders a single time-series chart for one termCode.
 * Falls back gracefully if config is null (shows raw termCode as title).
 *
 * @param {{
 *   config: object|null,
 *   seriesData: { timestamps_min: number[], values: number[] },
 *   currentTime?: number,
 *   tMax?: number,
 * }} props
 */
export default function TimeSeriesPanel({ config, seriesData, currentTime = 0, tMax = 240 }) {
  const title = config?.title ?? seriesData?.termCode ?? 'Unknown';
  const subtitle = config?.subtitle ?? '';
  const unit = config?.unit ?? '';
  const color = config?.color ?? 'var(--primary-color)';
  const yDomain = config?.yDomain ?? ['auto', 'auto'];
  const referenceAreas = config?.referenceAreas ?? [];
  const referenceLines = config?.referenceLines ?? [];

  const chartData = useMemo(() => {
    if (!seriesData) return [];
    return seriesData.timestamps_min.map((t, i) => ({
      time: parseFloat(t.toFixed(2)),
      value: parseFloat(seriesData.values[i].toFixed(4)),
    }));
  }, [seriesData]);

  const timestamps = seriesData?.timestamps_min;
  const values = seriesData?.values;
  const currentVal = timestamps && values ? interpolateAt(timestamps, values, currentTime) : null;
  const displayColor = resolveDisplayColor(config, currentVal ?? 0);
  const cursorT = parseFloat(currentTime.toFixed(2));

  return (
    <WidgetBase fit="contain">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
        <div>
          <div style={{ fontSize: '0.86rem', fontWeight: 700, color: 'var(--text-main-light)' }}>{title}</div>
          <div style={{ fontSize: '0.7rem', color: 'var(--text-muted-light)' }}>
            {subtitle ? `${subtitle}${unit ? ` · ${unit}` : ''}` : unit}
          </div>
        </div>
        {currentVal != null && (
          <div style={{ fontSize: '0.9rem', fontWeight: 800, fontVariantNumeric: 'tabular-nums', color: displayColor, transition: 'color 0.2s', background: `${displayColor}14`, border: `1px solid ${displayColor}44`, borderRadius: 7, padding: '0.15rem 0.6rem' }}>
            {unit === 'mg' ? currentVal.toFixed(0) : currentVal.toFixed(2)}
          </div>
        )}
      </div>
      <div style={{ flex: 1, minHeight: 0, minWidth: 0, position: 'relative' }}>
        <div style={{ position: 'absolute', inset: 0 }}>
        <ResponsiveContainer width="100%" height="100%" minWidth={0}>
          <LineChart data={chartData} margin={{ top: 6, right: 16, left: 0, bottom: 16 }}>
            <CartesianGrid stroke="var(--border)" strokeWidth={1} />
            <XAxis
              type="number" dataKey="time"
              domain={[0, Math.ceil(tMax)]}
              tick={{ fill: 'var(--text-muted-light)', fontSize: 10 }}
              axisLine={{ stroke: 'var(--border-strong)' }}
              tickLine={false} tickCount={6}
              tickFormatter={v => `${Math.round(v)}`}
              label={{ value: 'min', position: 'insideBottom', offset: -10, fill: 'var(--text-muted-light)', fontSize: 10 }}
            />
            <YAxis
              domain={yDomain}
              tick={{ fill: 'var(--text-muted-light)', fontSize: 10 }}
              axisLine={{ stroke: 'var(--border-strong)' }}
              tickLine={false} tickCount={5} width={48}
              tickFormatter={v => unit === 'mg' && v >= 1000 ? `${(v / 1000).toFixed(1)}k` : Number(v.toFixed(1))}
            />
            <Tooltip
              contentStyle={{ background: 'var(--surface)', border: `1px solid ${color}44`, borderRadius: 8, fontSize: '0.8rem', boxShadow: 'var(--shadow-md)' }}
              labelFormatter={v => `t = ${parseFloat(v).toFixed(1)} min`}
              formatter={v => [`${parseFloat(v).toFixed(unit === 'mg' ? 0 : 3)} ${unit}`, title]}
              itemStyle={{ color, fontWeight: 600 }}
              labelStyle={{ color: 'var(--text-muted-light)', paddingBottom: 2 }}
            />
            {referenceAreas.map((ra, i) => <ReferenceArea key={i} y1={ra.y1} y2={ra.y2} fill={ra.fill} />)}
            {referenceLines.map((rl, i) => (
              <ReferenceLine key={i} y={rl.y} stroke={rl.color} strokeDasharray="5 3" strokeWidth={1.5}
                label={{ value: rl.label, position: 'insideTopRight', fontSize: 9, fill: rl.color, fontWeight: 700 }}
              />
            ))}
            <ReferenceLine x={cursorT} stroke={displayColor} strokeWidth={1.5} strokeDasharray="4 2" opacity={0.7} />
            <Line
              type="monotone" dataKey="value"
              stroke={color} strokeWidth={2.5}
              dot={(props) => <CursorDot {...props} timestamps={timestamps} currentTime={currentTime} displayColor={displayColor} />}
              activeDot={{ r: 4, fill: color, stroke: 'var(--surface)', strokeWidth: 2 }}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
        </div>
      </div>
    </WidgetBase>
  );
}
