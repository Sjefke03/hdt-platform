import React from 'react';
import { Play, Pause, RotateCcw } from 'lucide-react';
import WidgetBase from './WidgetBase';

// Movable transport control for the shared dashboard timeline. Unlike the old
// fixed top bar, this is a normal grid widget — position it anywhere via its
// layout_config. It drives the dashboard's shared currentTime/playing state
// (passed in by the renderer), so every time-aware widget (trajectories, body
// maps) animates in lock-step.
export default function PlaybackPanel({
  title, currentTime = 0, tMax = 240, playing = false, onTimeChange, onPlayingChange,
}) {
  const pct = tMax > 0 ? (currentTime / tMax) * 100 : 0;
  return (
    <WidgetBase title={title ?? 'Replay'} fit="contain">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button
              type="button"
              onClick={() => onPlayingChange?.(!playing)}
              style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', padding: '0.45rem 1.1rem', borderRadius: 8, border: 'none', background: 'linear-gradient(135deg, var(--primary-color), var(--secondary-color))', color: '#fff', fontFamily: 'inherit', fontWeight: 600, fontSize: '0.85rem', cursor: 'pointer', boxShadow: '0 2px 8px rgba(22,62,44,0.2)' }}
            >
              {playing ? <><Pause size={15} />Pause</> : <><Play size={15} />Play</>}
            </button>
            <button
              type="button"
              onClick={() => { onPlayingChange?.(false); onTimeChange?.(0); }}
              className="btn btn-glass"
              style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', padding: '0.45rem 0.9rem', fontSize: '0.85rem', borderRadius: 8 }}
            >
              <RotateCcw size={14} />Reset
            </button>
          </div>
          <span style={{ marginLeft: 'auto', fontVariantNumeric: 'tabular-nums', fontWeight: 700, fontSize: '0.9rem', color: 'var(--text-main-light)' }}>
            t = {Number(currentTime).toFixed(1)} min
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          <span style={{ fontSize: '0.75rem', color: 'var(--text-muted-light)', minWidth: 16 }}>0</span>
          <input
            type="range" min={0} max={tMax} step={0.5}
            value={currentTime}
            onChange={e => { onPlayingChange?.(false); onTimeChange?.(parseFloat(e.target.value)); }}
            className="edes-slider"
            style={{ flex: 1, background: `linear-gradient(to right, var(--primary-color) ${pct}%, rgba(34,105,74,0.15) ${pct}%)` }}
          />
          <span style={{ fontSize: '0.75rem', color: 'var(--text-muted-light)', minWidth: 40 }}>{Math.round(tMax)} min</span>
        </div>
      </div>
    </WidgetBase>
  );
}
