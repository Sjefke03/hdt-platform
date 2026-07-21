import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import WidgetBase from './WidgetBase';

const SVG_LABELS = {
  digestive:   'Digestive System',
  circulatory: 'Circulatory System',
  muscle:      'Skeletal Muscle',
  endocrine:   'Endocrine System',
};

// Returns a HEX colour (concatenated with alpha suffixes below, so not a CSS var).
// Aligned to the TU/e palette: health green / amber / scarlet.
function resolveColor(measureConfig, rawValue) {
  if (!measureConfig) return '#119C76';
  if (measureConfig.thresholdDanger && rawValue >= measureConfig.thresholdDanger) return '#D72638';
  if (measureConfig.thresholdWarn && rawValue >= measureConfig.thresholdWarn) return '#E8A317';
  return measureConfig.color || '#119C76';
}

// A widget_rule's visual_state → a HEX colour. `visual_state.color` is used verbatim; a named
// `visual_state.glow` maps onto the same TU/e palette (so a manifest can say {"glow":"amber"}).
const GLOW_PALETTE = {
  amber: '#E8A317', warn: '#E8A317',
  red: '#D72638', danger: '#D72638', scarlet: '#D72638',
  green: '#119C76', ok: '#119C76',
};
function ruleColor(visualState) {
  if (!visualState) return '#E8A317';
  if (typeof visualState.color === 'string') return visualState.color;
  if (typeof visualState.glow === 'string') return GLOW_PALETTE[visualState.glow] || visualState.glow;
  return '#E8A317';
}

/**
 * BodyMapLayer — anatomy SVG with organ glow highlights + floating callout labels.
 *
 * @param {{
 *   svgKey: string,
 *   svgContent: string,
 *   markers: Array<{ organMarker: object, measureConfig: object|null, value: number, normalizedValue: number }>,
 *   ruleStyles: { [renderKey: string]: object }  // widget_rule restyles, keyed by structural render_key
 * }} props
 */
export default function BodyMapLayer({ svgKey, svgContent, markers, ruleStyles = {} }) {
  const containerRef = useRef(null);
  const [organCentroids, setOrganCentroids] = useState({});
  const styledRef = useRef(new Set());
  const svgLabel = SVG_LABELS[svgKey] ?? svgKey;

  // Measure organ centroids after SVG is injected (two rAF for layout stability)
  useLayoutEffect(() => {
    if (!svgContent || !containerRef.current) return;
    let rafId1, rafId2;
    rafId1 = requestAnimationFrame(() => {
      rafId2 = requestAnimationFrame(() => {
        const container = containerRef.current;
        if (!container) return;
        const cr = container.getBoundingClientRect();
        if (!cr.width) return;
        const centroids = {};
        markers.forEach(({ organMarker }) => {
          const group = container.querySelector(`g[id="${organMarker.organGroupId}"]`);
          if (!group) return;
          const gr = group.getBoundingClientRect();
          if (!gr.width && !gr.height) return;
          centroids[organMarker.organGroupId] = {
            cx: ((gr.left + gr.width / 2 - cr.left) / cr.width) * 100,
            cy: ((gr.top + gr.height / 2 - cr.top) / cr.height) * 100,
          };
        });
        setOrganCentroids(centroids);
      });
    });
    return () => { cancelAnimationFrame(rafId1); cancelAnimationFrame(rafId2); };
  }, [svgContent, markers]);

  // Apply the organ styling imperatively, recomputed every tick as a full end-state per group:
  //   1. organMarker value-glow (a bound observable's magnitude → glow size / threshold colour);
  //   2. widget_rule restyle, which OVERRIDES on its target render_key — the ontology-bound
  //      conditional styling: it RECOLOURS the organ (fill) and adds a strong glow, so the model
  //      reacts as clearly as a graph line (e.g. glucose ≥ threshold → the pancreas turns amber/red).
  // Recolouring overrides child fills (leaving `fill="none"` outlines alone); a null fill clears the
  // override back to the anatomical colour. Groups touched last tick but not this one are fully reset,
  // so a rule that stops matching during playback reverts its organ.
  useEffect(() => {
    if (!svgContent || !containerRef.current) return;
    const container = containerRef.current;

    // desired end-state per organ group id → { filter, opacity, fill|null }
    const desired = new Map();
    markers.forEach(({ organMarker, measureConfig, value, normalizedValue }) => {
      const col = resolveColor(measureConfig, value);
      const gs = 4 + normalizedValue * 20;
      desired.set(organMarker.organGroupId, {
        filter: `drop-shadow(0 0 ${gs}px ${col}bb) drop-shadow(0 0 ${gs * 0.5}px ${col}66)`,
        opacity: String(0.75 + normalizedValue * 0.25),
        fill: null, // marker glow only — keep the anatomical fill
      });
    });
    Object.entries(ruleStyles || {}).forEach(([renderKey, visualState]) => {
      const col = ruleColor(visualState);
      desired.set(renderKey, {
        filter: `drop-shadow(0 0 22px ${col}) drop-shadow(0 0 12px ${col}cc)`,
        opacity: typeof visualState?.opacity === 'number' ? String(visualState.opacity) : '1',
        fill: col, // the rule recolours the organ
      });
    });

    const setFill = (group, col) => {
      // Override only elements with a real fill; leave `fill="none"` outlines. Clearing to ''
      // reverts each element to its own fill attribute (the anatomical colour).
      group.querySelectorAll('[fill]').forEach((el) => {
        if (el.getAttribute('fill') !== 'none') el.style.fill = col || '';
      });
    };

    desired.forEach(({ filter, opacity, fill }, id) => {
      const group = container.querySelector(`g[id="${id}"]`);
      if (!group) return;
      group.style.filter = filter;
      group.style.transition = 'filter 0.35s ease, fill 0.35s ease';
      group.style.opacity = opacity;
      setFill(group, fill);
    });

    styledRef.current.forEach((id) => {
      if (!desired.has(id)) {
        const g = container.querySelector(`g[id="${id}"]`);
        if (g) { g.style.filter = ''; g.style.opacity = ''; setFill(g, null); }
      }
    });
    styledRef.current = new Set(desired.keys());
  }, [svgContent, markers, ruleStyles]);

  return (
    <WidgetBase fit="contain">
    <div
      ref={containerRef}
      className="edes-svg-overlay"
      style={{ position: 'relative', flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column', overflow: 'visible', paddingTop: '2rem', paddingBottom: '2rem' }}
    >
      {/* System label badge */}
      <div style={{ position: 'absolute', top: 8, left: 12, zIndex: 20, fontSize: '0.68rem', fontWeight: 700, letterSpacing: '0.07em', textTransform: 'uppercase', color: 'var(--text-muted-light)', background: 'var(--surface)', borderRadius: 6, padding: '2px 8px', border: '1px solid var(--border)' }}>
        {svgLabel}
      </div>

      {/* Anatomy SVG */}
      <div
        className="edes-svg-inner"
        style={{ width: '100%', flex: 1, position: 'relative' }}
        dangerouslySetInnerHTML={{ __html: svgContent }}
      />

      {/* Overlay SVG: quadratic Bézier connector lines + organ dots */}
      <svg
        viewBox="0 0 100 100"
        preserveAspectRatio="none"
        style={{ position: 'absolute', top: 0, left: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 8, overflow: 'visible' }}
      >
        <defs>
          {markers.map(({ organMarker, measureConfig, value }) => {
            const col = resolveColor(measureConfig, value);
            return (
              <radialGradient key={`rg-${organMarker.termCode}`} id={`rg-${organMarker.termCode}`}>
                <stop offset="0%" stopColor={col} stopOpacity="0.5" />
                <stop offset="100%" stopColor={col} stopOpacity="0" />
              </radialGradient>
            );
          })}
        </defs>

        {markers.map(({ organMarker, measureConfig, value, normalizedValue }) => {
          const centroid = organCentroids[organMarker.organGroupId];
          if (!centroid) return null;
          const col = resolveColor(measureConfig, value);
          const ox = centroid.cx;
          const oy = centroid.cy;
          const { x: lx, y: ly } = organMarker.labelPos;
          const mx = (ox + lx) / 2;
          const my = Math.min(oy, ly) - 3;
          const pulseR = 1.5 + normalizedValue * 2;
          return (
            <g key={organMarker.termCode}>
              <circle cx={ox} cy={oy} r={pulseR * 2.5} fill={`url(#rg-${organMarker.termCode})`} />
              <path d={`M ${ox} ${oy} Q ${mx} ${my} ${lx} ${ly}`} fill="none" stroke={col} strokeWidth={0.35} strokeDasharray="2 1.5" opacity={0.55 + normalizedValue * 0.4} />
              <circle cx={ox} cy={oy} r={pulseR} fill={col} fillOpacity={0.25 + normalizedValue * 0.2} stroke={col} strokeWidth={0.4} opacity={0.85} />
              <circle cx={ox} cy={oy} r={pulseR + 1.5} fill="none" stroke={col} strokeWidth={0.25} opacity={0.3 + normalizedValue * 0.25} />
              <circle cx={lx} cy={ly} r={1.2} fill={col} stroke="white" strokeWidth={0.4} opacity={0.9} />
            </g>
          );
        })}
      </svg>

      {/* Floating label callouts */}
      {markers.map(({ organMarker, measureConfig, value, normalizedValue }) => {
        const col = resolveColor(measureConfig, value);
        const onLeft = organMarker.labelSide === 'left' || organMarker.labelPos.x < 50;
        const unit = measureConfig?.unit ?? '';
        const label = measureConfig?.title ?? organMarker.termCode;
        return (
          <div
            key={organMarker.termCode}
            style={{
              position: 'absolute',
              left: `${organMarker.labelPos.x}%`,
              top: `${organMarker.labelPos.y}%`,
              transform: onLeft ? 'translate(-90%, -50%)' : 'translate(2%, -50%)',
              zIndex: 12, pointerEvents: 'none',
              display: 'flex', flexDirection: onLeft ? 'row-reverse' : 'row',
              alignItems: 'center', gap: '5px',
              ...(onLeft ? { paddingLeft: '2px' } : { paddingRight: '2px' }),
            }}
          >
            {/* Icon bubble */}
            <div style={{ width: 22, height: 22, borderRadius: '50%', background: `${col}22`, border: `2px solid ${col}`, boxShadow: `0 0 ${8 + normalizedValue * 10}px ${col}77`, display: 'flex', alignItems: 'center', justifyContent: 'center', color: col, flexShrink: 0, transition: 'box-shadow 0.3s ease' }}>
              {organMarker.icon ? React.cloneElement(organMarker.icon, { size: 10 }) : null}
            </div>
            {/* Text callout */}
            <div style={{ background: 'var(--surface)', border: `1.5px solid ${col}55`, borderRadius: 8, padding: '3px 8px', boxShadow: `var(--shadow-sm)`, display: 'flex', flexDirection: 'column', gap: 1, textAlign: onLeft ? 'right' : 'left' }}>
              <span style={{ fontSize: '0.6rem', fontWeight: 600, color: 'var(--text-muted-light)', letterSpacing: '0.05em', textTransform: 'uppercase', lineHeight: 1 }}>{organMarker.organGroupId}</span>
              <span style={{ fontSize: '0.78rem', fontWeight: 800, color: col, fontVariantNumeric: 'tabular-nums', lineHeight: 1.2, transition: 'color 0.2s ease' }}>
                {value.toFixed(unit === 'mg' ? 0 : 2)}&thinsp;{unit}
              </span>
              <span style={{ fontSize: '0.58rem', color: 'var(--text-muted-light)', lineHeight: 1 }}>{label}</span>
            </div>
          </div>
        );
      })}
    </div>
    </WidgetBase>
  );
}
