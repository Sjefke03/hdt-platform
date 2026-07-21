import React, { useEffect, useState } from 'react';
import TimeSeriesPlayback from '../../viz/panels/TimeSeriesPlayback';
import {
  TimeSeriesPanel, ScalarPanel, ClassificationPanel, MetricSetPanel,
  DiagnosisStrip, BodyMapLayer, WidgetBase, RunBrowserPanel,
  ScenarioRunnerPanel, CoefficientControlPanel, FoodLogPanel,
  PlaybackPanel, OgttInputPanel, MealSequencePanel, interpolateAt,
  evaluateRules,
} from '@ds/widgets';
import { useDashboardInteraction } from './DashboardInteractionContext';
import { SVG_URLS } from '../../utils/svgUrls.js';

function BodyMapLayerWrapper({ display_config, runOutputs, currentTime, rules, bindings }) {
  const [svgContent, setSvgContent] = useState('');
  const svgKey = display_config?.svgKey;
  const organMarkers = display_config?.organMarkers || [];
  // Display unit comes from the bound term (served on the binding, unit_term-backed), not a
  // display_config copy — map term_code → unit so each organ callout shows the model's unit.
  const unitByTerm = {};
  (bindings || []).forEach((b) => { if (b.unit) unitByTerm[b.term_code] = b.unit; });

  useEffect(() => {
    if (!svgKey || !SVG_URLS[svgKey]) return;
    fetch(SVG_URLS[svgKey]).then(r => r.text()).then(setSvgContent).catch(() => {});
  }, [svgKey]);

  // widget_rule conditional restyle: resolve which structural render targets (SVG group ids,
  // via a structural_term's render_key) light up right now, and with what visual_state. The
  // source observable's value/presence is read from the run outputs at the current playback time.
  const ruleStyles = {};
  for (const [renderKey, visualState] of evaluateRules(rules || [], runOutputs, currentTime)) {
    ruleStyles[renderKey] = visualState;
  }

  const markers = organMarkers.map(om => {
    const data = runOutputs?.[om.termCode];
    let value = 0;
    if (data?.timestamps_min) {
      value = interpolateAt(data.timestamps_min, data.values, currentTime);
    } else if (om.valueKey && data && typeof data === 'object') {
      value = data[om.valueKey] ?? 0;
    } else if (typeof data === 'number') {
      value = data;
    }
    const normalizeMax = om.normalizeMax ?? 1;
    const normalizedValue = Math.min(1, Math.max(0, value / normalizeMax));
    return {
      organMarker: {
        organGroupId: om.organGroupId,
        labelPos: om.labelPos,
        labelSide: om.labelSide,
        termCode: om.termCode,
      },
      measureConfig: {
        color: om.color ?? '#22c55e',
        thresholdWarn: om.thresholdWarn,
        thresholdDanger: om.thresholdDanger,
        unit: unitByTerm[om.termCode] ?? om.unit ?? '',
        title: om.label ?? om.termCode,
      },
      value,
      normalizedValue,
    };
  });

  return (
    <BodyMapLayer
      svgKey={svgKey}
      svgContent={svgContent}
      markers={markers}
      ruleStyles={ruleStyles}
    />
  );
}

// Maps component_key → primitive panel, passing display_config directly as config.
// display_config shape in DB matches each panel's config prop contract exactly.
// Every case returns at minimum a WidgetBase with the widget title — never null.
export default function WidgetRenderer({ widget, runOutputs, diagnoses, advices, currentTime, tMax: externalTMax, onTimeChange, playing, onPlayingChange }) {
  // Coerce with `||` not a destructure default: a widget row can store display_config
  // (and bindings) as SQL NULL, and a default only fills `undefined`, so `null` would
  // otherwise flow straight into panels that read config.xxx and crash.
  const { component_key } = widget;
  const display_config = widget.display_config || {};
  const bindings = widget.bindings || [];
  const interaction = useDashboardInteraction();
  const serviceTerms = interaction?.serviceTerms ?? [];
  const primaryTermCode = bindings[0]?.term_code;
  const primaryData = primaryTermCode ? runOutputs?.[primaryTermCode] : null;
  const boundTerm = primaryTermCode ? serviceTerms.find(t => t.code === primaryTermCode) : null;

  // Ontology-driven labelling: a graph's title is the bound term's display_name and
  // its subheader the ontology code, so it always reflects the term it shows. An
  // explicit display_config.title / .subtitle still overrides.
  const cfg = {
    ...display_config,
    title: display_config?.title ?? boundTerm?.name ?? widget.title ?? component_key,
    subtitle: display_config?.subtitle ?? (boundTerm ? primaryTermCode : null),
    // unit falls back to the bound term's served unit when display_config omits it (a
    // display_config unit stays only as an explicit axis override — data-arch §4).
    unit: display_config?.unit ?? bindings[0]?.unit,
  };
  const title = cfg.title;

  const tMax = externalTMax ?? (primaryData?.timestamps_min
    ? Math.max(...primaryData.timestamps_min)
    : 240);

  // When a bound term can't be resolved in the selected run's outputs, say so explicitly
  // instead of rendering a blank box — a silent empty widget reads as "broken". This names the
  // unresolved term so a binding ↔ model-output-key mismatch is diagnosable at a glance.
  const unresolvedMsg = primaryTermCode
    ? `No data for ${primaryTermCode} in this run.`
    : 'No term bound.';
  const empty = (
    <WidgetBase title={title} fit="contain">
      <div style={{ fontSize: '0.78rem', color: 'var(--text-muted-light)' }}>{unresolvedMsg}</div>
    </WidgetBase>
  );

  switch (component_key) {
    case 'TimeSeriesPanel':
      if (!primaryData) return empty;
      return (
        <TimeSeriesPanel
          config={cfg}
          seriesData={primaryData}
          currentTime={currentTime}
          tMax={tMax}
        />
      );

    case 'ScalarPanel': {
      if (primaryTermCode && !primaryData) return empty;
      const raw = primaryData;
      const value = typeof raw === 'number' ? raw : (raw?.v ?? raw?.value ?? 0);
      return <ScalarPanel config={cfg} value={value} />;
    }

    case 'ClassificationPanel':
      if (primaryTermCode && !primaryData) return empty;
      return <ClassificationPanel config={cfg} data={primaryData} />;

    case 'MetricSetPanel': {
      const metrics = display_config.metrics ?? [];
      // A single binding whose value is a plain object is a *bundle* (e.g. the
      // fitted-parameter dict {k1, k5, …}); pass it through so MetricSetPanel
      // enumerates its keys. Otherwise map one scalar binding per metric.
      const single = bindings.length === 1 ? runOutputs?.[bindings[0]?.term_code] : undefined;
      const isBundle = single && typeof single === 'object' && !Array.isArray(single)
        && typeof single.v !== 'number' && typeof single.value !== 'number';
      let data = {};
      if (isBundle) {
        data = single;
      } else {
        for (let i = 0; i < metrics.length; i++) {
          const tc = bindings[i]?.term_code;
          const raw = tc ? runOutputs?.[tc] : undefined;
          if (raw !== undefined && raw !== null) {
            data[metrics[i].key] = typeof raw === 'number' ? raw : (raw?.v ?? raw?.value ?? raw);
          }
        }
      }
      if (!Object.keys(data).length) return empty;
      return <MetricSetPanel config={cfg} data={data} />;
    }

    case 'DiagnosisStrip': {
      const diagItems = [];
      const advItems  = [];
      for (const b of bindings) {
        const val = runOutputs?.[b.term_code];
        if (!val || typeof val !== 'object') continue;
        if (b.term_code.startsWith('HDT-ADVICE-')) {
          if (val.present) advItems.push({ name: val.name, message: val.message });
        } else {
          if (val.present) diagItems.push({ name: val.name ?? b.term_code, present: true, evidence: val.evidence });
        }
      }
      if (!diagItems.length && !advItems.length) return empty;
      return <DiagnosisStrip diagnoses={diagItems} advices={advItems} />;
    }

    case 'TimeSeriesPlayback':
      return (
        <TimeSeriesPlayback
          outputs={runOutputs}
          diagnoses={diagnoses}
          advices={advices}
          currentTime={currentTime}
          title={title}
        />
      );

    case 'BodyMapLayer':
      return (
        <BodyMapLayerWrapper
          display_config={display_config}
          runOutputs={runOutputs}
          currentTime={currentTime}
          rules={widget.rules ?? []}
          bindings={bindings}
        />
      );

    // ── Interactive control widgets (read/write the dashboard interaction context) ──
    case 'RunBrowserPanel':
      return <RunBrowserPanel config={display_config} title={title} />;

    case 'ScenarioRunnerPanel':
      return <ScenarioRunnerPanel config={display_config} title={title} />;

    case 'CoefficientControlPanel':
      return <CoefficientControlPanel config={display_config} title={title} bindings={bindings} />;

    case 'FoodLogPanel':
      return <FoodLogPanel config={display_config} title={title} />;

    case 'OgttInputPanel':
      return <OgttInputPanel config={display_config} title={title} />;

    case 'MealSequencePanel':
      return <MealSequencePanel config={display_config} title={title} />;

    case 'PlaybackPanel':
      return (
        <PlaybackPanel
          title={title}
          currentTime={currentTime}
          tMax={tMax}
          playing={playing}
          onTimeChange={onTimeChange}
          onPlayingChange={onPlayingChange}
        />
      );

    default:
      return (
        <WidgetBase>
          <div style={{ fontSize: '0.86rem', fontWeight: 700, color: 'var(--text-main-light)' }}>{title}</div>
        </WidgetBase>
      );
  }
}
