import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Play, Pause, RotateCcw } from 'lucide-react';
import registry from '../registry';
import {
  TimeSeriesPanel, ScalarPanel, ClassificationPanel, MetricSetPanel,
  BodyMapLayer, DiagnosisStrip, WidgetBase, interpolateAt,
} from '@ds/widgets';
import { SVG_URLS } from '../../utils/svgUrls.js';

function resolveOrganValue(organMarker, outputConfig, outputData, currentTime) {
  const type = outputConfig?.displayType ?? 'timeseries';
  switch (type) {
    case 'timeseries': {
      const v = interpolateAt(outputData.timestamps_min, outputData.values, currentTime);
      const norm = outputConfig?.normalizeMax
        ? Math.min(1, Math.max(0, v / outputConfig.normalizeMax)) : 0;
      return { value: v, normalizedValue: norm };
    }
    case 'scalar': {
      const v = typeof outputData === 'number'
        ? outputData
        : (outputData?.[organMarker.valueKey ?? 'value'] ?? 0);
      const maxN = organMarker.normalizeMax ?? outputConfig?.normalizeMax ?? 1;
      return { value: v, normalizedValue: Math.min(1, Math.max(0, v / maxN)) };
    }
    case 'classification': {
      const label = typeof outputData === 'string' ? outputData : outputData?.label;
      const level = outputConfig?.levels?.find(l => l.label === label);
      const nv = level?.normalizedValue ?? 0;
      return { value: nv, normalizedValue: nv };
    }
    case 'metric_set': {
      const v = organMarker.valueKey ? (outputData?.[organMarker.valueKey] ?? 0) : 0;
      const maxN = organMarker.normalizeMax ?? 1;
      return { value: v, normalizedValue: Math.min(1, Math.max(0, v / maxN)) };
    }
    default:
      return { value: 0, normalizedValue: 0 };
  }
}

/**
 * TimeSeriesPlayback — ontology-driven visualization orchestrator with playback controls.
 *
 * Reads the viz registry (populated by manifest side-effect imports) to determine
 * which chart panels and organ map layers to render. Supports four output types:
 * timeseries, scalar, classification, metric_set. Adding a new model's
 * visualizations requires only a new manifest file — no changes here.
 *
 * @param {{
 *   outputs: Object,
 *   diagnoses?: Array,
 *   advices?: Array,
 * }} props
 */
export default function TimeSeriesPlayback({ outputs, diagnoses = [], advices = [], currentTime: externalTime, title }) {
  const controlled = externalTime !== undefined;
  const [internalTime, setInternalTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const currentTime = controlled ? externalTime : internalTime;
  const setCurrentTime = controlled ? () => {} : setInternalTime;
  const [svgContent, setSvgContent] = useState({});
  const playRef = useRef(null);
  const loadedSvgKeys = useRef(new Set());

  useEffect(() => { if (!controlled) { setInternalTime(0); setPlaying(false); } }, [outputs]); // eslint-disable-line react-hooks/exhaustive-deps

  const { timeseriesData, scalarData, classificationData, metricSetData } = useMemo(() => {
    const timeseriesData = {}, scalarData = {}, classificationData = {}, metricSetData = {};
    if (!outputs) return { timeseriesData, scalarData, classificationData, metricSetData };
    Object.entries(outputs).forEach(([key, val]) => {
      if (key === 'diagnoses' || key === 'advices') return;
      const config = registry.getMeasurement(key);
      const displayType = config?.displayType
        ?? (val && Array.isArray(val.timestamps_min) && Array.isArray(val.values)
          ? 'timeseries' : null);
      if (displayType === 'timeseries') timeseriesData[key] = val;
      else if (displayType === 'scalar') scalarData[key] = val;
      else if (displayType === 'classification') classificationData[key] = val;
      else if (displayType === 'metric_set') metricSetData[key] = val;
    });
    return { timeseriesData, scalarData, classificationData, metricSetData };
  }, [outputs]);

  const timeseriesPanels = useMemo(() =>
    Object.keys(timeseriesData)
      .map(k => ({ termCode: k, config: registry.getMeasurement(k), seriesData: timeseriesData[k] }))
      .sort((a, b) => (a.config?.priority ?? 999) - (b.config?.priority ?? 999)),
    [timeseriesData]);

  const scalarPanels = useMemo(() =>
    Object.keys(scalarData)
      .map(k => ({ termCode: k, config: registry.getMeasurement(k), value: typeof scalarData[k] === 'number' ? scalarData[k] : scalarData[k]?.value ?? 0 }))
      .sort((a, b) => (a.config?.priority ?? 999) - (b.config?.priority ?? 999)),
    [scalarData]);

  const classificationPanels = useMemo(() =>
    Object.keys(classificationData)
      .map(k => ({ termCode: k, config: registry.getMeasurement(k), data: classificationData[k] }))
      .sort((a, b) => (a.config?.priority ?? 999) - (b.config?.priority ?? 999)),
    [classificationData]);

  const metricSetPanels = useMemo(() =>
    Object.keys(metricSetData)
      .map(k => ({ termCode: k, config: registry.getMeasurement(k), data: metricSetData[k] }))
      .sort((a, b) => (a.config?.priority ?? 999) - (b.config?.priority ?? 999)),
    [metricSetData]);

  const tMax = useMemo(() => {
    const all = Object.values(timeseriesData);
    if (!all.length) return 240;
    return Math.max(...all.flatMap(s => s.timestamps_min));
  }, [timeseriesData]);

  const currentValues = useMemo(() => {
    const vals = {};
    Object.entries(timeseriesData).forEach(([termCode, s]) => {
      vals[termCode] = interpolateAt(s.timestamps_min, s.values, currentTime);
    });
    return vals;
  }, [timeseriesData, currentTime]);

  const svgKeysNeeded = useMemo(() => {
    const keys = new Set();
    registry.getAllOrganMarkers().forEach(m => {
      if (outputs?.[m.termCode] !== undefined) keys.add(m.svgKey);
    });
    return [...keys];
  }, [outputs]);

  useEffect(() => {
    svgKeysNeeded.forEach(key => {
      if (loadedSvgKeys.current.has(key)) return;
      const url = SVG_URLS[key];
      if (!url) return;
      loadedSvgKeys.current.add(key);
      fetch(url)
        .then(r => r.text())
        .then(text => setSvgContent(prev => ({ ...prev, [key]: text })))
        .catch(() => { loadedSvgKeys.current.delete(key); });
    });
  }, [svgKeysNeeded]);

  const markersBySvg = useMemo(() => {
    const byKey = {};
    registry.getAllOrganMarkers().forEach(organMarker => {
      if (outputs?.[organMarker.termCode] === undefined) return;
      const outputConfig = registry.getMeasurement(organMarker.termCode);
      const outputData = outputs[organMarker.termCode];
      const { value, normalizedValue } = resolveOrganValue(organMarker, outputConfig, outputData, currentTime);
      if (!byKey[organMarker.svgKey]) byKey[organMarker.svgKey] = [];
      byKey[organMarker.svgKey].push({ organMarker, measureConfig: outputConfig, value, normalizedValue });
    });
    return byKey;
  }, [outputs, currentTime]);

  useEffect(() => {
    if (controlled || !playing) { clearInterval(playRef.current); return; }
    playRef.current = setInterval(() => {
      setInternalTime(t => {
        const next = t + 1.5;
        if (next >= tMax) { setPlaying(false); return tMax; }
        return next;
      });
    }, 60);
    return () => clearInterval(playRef.current);
  }, [controlled, playing, tMax]);

  const resetTime = useCallback(() => { setInternalTime(0); setPlaying(false); }, []);

  const hasAnyData = timeseriesPanels.length > 0 || scalarPanels.length > 0
    || classificationPanels.length > 0 || metricSetPanels.length > 0;

  if (!hasAnyData) return (
    <WidgetBase>
      {title && <div style={{ fontSize: '0.86rem', fontWeight: 700, color: 'var(--text-main-light)' }}>{title}</div>}
    </WidgetBase>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1.25rem' }}>

      {!controlled && timeseriesPanels.length > 0 && (
        <div className="glass" style={{ padding: '1rem 1.5rem', display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', gap: '0.5rem' }}>
              <button
                onClick={() => setPlaying(p => !p)}
                style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', padding: '0.45rem 1.1rem', borderRadius: 8, border: 'none', background: 'linear-gradient(135deg, var(--primary-color), var(--secondary-color))', color: '#fff', fontFamily: 'inherit', fontWeight: 600, fontSize: '0.85rem', cursor: 'pointer', boxShadow: '0 2px 8px rgba(22,62,44,0.2)' }}
              >
                {playing ? <><Pause size={15} />Pause</> : <><Play size={15} />Play</>}
              </button>
              <button onClick={resetTime} className="btn btn-glass" style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', padding: '0.45rem 0.9rem', fontSize: '0.85rem', borderRadius: 8 }}>
                <RotateCcw size={14} />Reset
              </button>
            </div>
            <span style={{ marginLeft: 'auto', fontVariantNumeric: 'tabular-nums', fontWeight: 700, fontSize: '0.9rem', color: 'var(--text-main-light)' }}>
              t = {currentTime.toFixed(1)} min
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
            <span style={{ fontSize: '0.75rem', color: 'var(--text-muted-light)', minWidth: 16 }}>0</span>
            <input
              type="range" min={0} max={tMax} step={0.5}
              value={currentTime}
              onChange={e => { setPlaying(false); setCurrentTime(parseFloat(e.target.value)); }}
              className="edes-slider"
              style={{ background: `linear-gradient(to right, var(--primary-color) ${(currentTime / tMax) * 100}%, rgba(34,105,74,0.15) ${(currentTime / tMax) * 100}%)` }}
            />
            <span style={{ fontSize: '0.75rem', color: 'var(--text-muted-light)', minWidth: 40 }}>{Math.round(tMax)} min</span>
          </div>

          <div style={{ display: 'flex', gap: '1.5rem', flexWrap: 'wrap' }}>
            {timeseriesPanels.map(({ termCode, config }) => {
              const v = currentValues[termCode] ?? 0;
              const color = config?.color ?? 'var(--primary-color)';
              const unit = config?.unit ?? '';
              const title = config?.title ?? termCode;
              const displayColor = (config?.thresholdDanger && v >= config.thresholdDanger) ? '#ef4444'
                : (config?.thresholdWarn && v >= config.thresholdWarn) ? '#fbbf24' : color;
              const n = config?.normalizeMax ? Math.min(1, v / config.normalizeMax) : 0;
              return (
                <div key={termCode} style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
                  <div style={{ width: 9, height: 9, borderRadius: '50%', background: displayColor, boxShadow: `0 0 ${3 + n * 7}px ${displayColor}` }} />
                  <span style={{ fontSize: '0.79rem', color: 'var(--text-muted-light)' }}>{title}:</span>
                  <span style={{ fontSize: '0.85rem', fontWeight: 700, color: displayColor, fontVariantNumeric: 'tabular-nums', transition: 'color 0.2s' }}>
                    {v.toFixed(unit === 'mg' ? 0 : 2)}&thinsp;{unit}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {Object.keys(markersBySvg).length > 0 && (
        <div style={{ display: 'flex', gap: '0.75rem', height: '440px' }}>
          {Object.entries(markersBySvg).map(([svgKey, markerList]) => (
            <BodyMapLayer
              key={svgKey}
              svgKey={svgKey}
              svgContent={svgContent[svgKey] ?? ''}
              markers={markerList}
            />
          ))}
        </div>
      )}

      {classificationPanels.length > 0 && (
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          {classificationPanels.map(({ termCode, config, data }) => (
            <div key={termCode} style={{ flex: '1 1 200px' }}>
              <ClassificationPanel config={config} data={data} />
            </div>
          ))}
        </div>
      )}

      {(timeseriesPanels.length > 0 || metricSetPanels.length > 0) && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '1rem' }}>
          {timeseriesPanels.map(({ termCode, config, seriesData }) => (
            <TimeSeriesPanel
              key={termCode}
              config={config}
              seriesData={seriesData}
              currentTime={currentTime}
              tMax={tMax}
            />
          ))}
          {metricSetPanels.map(({ termCode, config, data }) => (
            <div key={termCode} style={{ gridColumn: '1 / -1' }}>
              <MetricSetPanel config={config} data={data} />
            </div>
          ))}
        </div>
      )}

      {scalarPanels.length > 0 && (
        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
          {scalarPanels.map(({ termCode, config, value }) => (
            <div key={termCode} style={{ flex: '1 1 180px' }}>
              <ScalarPanel config={config} value={value} />
            </div>
          ))}
        </div>
      )}

      <DiagnosisStrip diagnoses={diagnoses} advices={advices} />
    </div>
  );
}
