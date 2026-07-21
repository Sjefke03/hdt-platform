import React, { useState, useRef, useEffect, useMemo } from 'react';
import WidgetRenderer from './WidgetRenderer';
import { useDashboardInteraction } from './DashboardInteractionContext';

// Renders a single dashboard from DB config using a 12-column CSS grid.
// layout_config: {x, y, w, h} — x/y are zero-based column/row positions.
// When wrapped in a DashboardInteractionProvider, the displayed outputs come from
// the context (selected case or live interactive run); props remain a fallback.
export default function DynamicDashboard({ dashboardConfig, latestRunOutputs: latestRunOutputsProp = {}, diagnoses: diagnosesProp = [], advices: advicesProp = [] }) {
  const [currentTime, setCurrentTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const playRef = useRef(null);
  const { widgets = [] } = dashboardConfig;

  const interaction = useDashboardInteraction();
  const latestRunOutputs = interaction ? interaction.outputs : latestRunOutputsProp;
  const diagnoses        = interaction ? interaction.diagnoses : diagnosesProp;
  const advices          = interaction ? interaction.advices : advicesProp;

  const tMax = useMemo(() => {
    let max = 0;
    Object.values(latestRunOutputs).forEach(v => {
      if (Array.isArray(v?.timestamps_min) && v.timestamps_min.length)
        max = Math.max(max, ...v.timestamps_min);
    });
    return max || 240;
  }, [latestRunOutputs]);

  useEffect(() => { setCurrentTime(0); setPlaying(false); }, [latestRunOutputs]);

  useEffect(() => {
    if (!playing) { clearInterval(playRef.current); return; }
    playRef.current = setInterval(() => {
      setCurrentTime(t => {
        const next = t + 1.5;
        if (next >= tMax) { setPlaying(false); return tMax; }
        return next;
      });
    }, 60);
    return () => clearInterval(playRef.current);
  }, [playing, tMax]);

  // Transport controls are an explicit, placeable widget (PlaybackPanel) — the
  // dashboard no longer auto-injects a fixed replay bar. A dashboard animates only
  // when its builder adds a Replay/Playback widget, which drives currentTime/playing
  // here via onTimeChange/onPlayingChange (see WidgetRenderer).
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(12, 1fr)', gridAutoRows: '5rem', gap: '1rem' }}>
        {widgets.map(widget => {
          const lc = widget.layout_config || {};
          return (
            <div
              key={widget.id}
              style={{ gridColumn: `${(lc.x ?? 0) + 1} / span ${lc.w ?? 12}`, gridRow: `${(lc.y ?? 0) + 1} / span ${lc.h ?? 4}`, minHeight: 0 }}
            >
              <WidgetRenderer
                widget={widget}
                runOutputs={latestRunOutputs}
                diagnoses={diagnoses}
                advices={advices}
                currentTime={currentTime}
                tMax={tMax}
                onTimeChange={setCurrentTime}
                playing={playing}
                onPlayingChange={setPlaying}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
