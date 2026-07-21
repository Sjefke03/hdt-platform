// Single source of truth for widget metadata, shared by both apps. The management
// Dashboard Builder reads it for the palette (icon/label), the property editor
// (configFields), default/minimum grid sizes, and live previews (component +
// sample). The user app keeps its own data-binding switch (WidgetRenderer) but can
// read default sizes/metadata from here too. Add a new widget = one entry here.
//
// `preview`:
//   'component' → render `component` with sample.config + sample.props
//   'control'   → render `component` inside a mock interaction provider (no data)
//   'bodymap'   → builder fetches the SVG and renders BodyMapLayer with sample markers
//   'static'    → builder shows a lightweight static placeholder (component lives elsewhere)

import ScalarPanel from './ScalarPanel.jsx';
import TimeSeriesPanel from './TimeSeriesPanel.jsx';
import MetricSetPanel from './MetricSetPanel.jsx';
import ClassificationPanel from './ClassificationPanel.jsx';
import DiagnosisStrip from './DiagnosisStrip.jsx';
import BodyMapLayer from './BodyMapLayer.jsx';
import CoefficientControlPanel from './CoefficientControlPanel.jsx';
import ScenarioRunnerPanel from './ScenarioRunnerPanel.jsx';
import RunBrowserPanel from './RunBrowserPanel.jsx';
import FoodLogPanel from './FoodLogPanel.jsx';
import OgttInputPanel from './OgttInputPanel.jsx';
import MealSequencePanel from './MealSequencePanel.jsx';
import PlaybackPanel from './PlaybackPanel.jsx';

const SAMPLE_TS = {
  timestamps_min: [0, 20, 40, 60, 80, 100, 120, 140, 160, 180, 200, 220],
  values: [5, 6.4, 7.6, 7.1, 6.3, 5.6, 5.2, 5.0, 4.9, 5.1, 5.0, 5.2],
};

// Mock service terms the Dashboard Builder feeds the interactive controls so they
// preview real sliders/dropdowns/toggles without a live model run.
export const SAMPLE_SERVICE_TERMS = [
  {
    code: 'HDT-EDES-OGTT4-PARAMS', io_type: 'INPUT', data_type: 'CONCEPT', name: 'Parameters',
    attributes: { fields: [
      { key: 'k1', label: 'k1 — gut absorption',   min: 0.005, max: 0.15, step: 0.001, decimals: 3 },
      { key: 'k5', label: 'k5 — insulin secretion', min: 0.005, max: 0.08, step: 0.001, decimals: 3 },
    ] },
  },
  { code: 'HDT-EDES-MEAL-DOSE', io_type: 'INPUT', data_type: 'SCALAR', name: 'Meal dose',
    attributes: { min: 5, max: 150, step: 1, default: 75, unit: 'g', decimals: 0 } },
  { code: 'HDT-EDES-SCENARIO', io_type: 'INPUT', data_type: 'CATEGORICAL', name: 'Scenario',
    attributes: { options: ['ogtt3', 'ogtt4', 'cgm'] } },
];

export const SAMPLE_RUNS = [
  { run_id: 'demo-1', run_type: 'simulation',  status: 'COMPLETED', run_at: null, input_payload: { 'HDT-EDES-MEAL-DOSE': { value: 75000 } } },
  { run_id: 'demo-2', run_type: 'auto_trigger', status: 'COMPLETED', run_at: null, input_payload: { 'HDT-EDES-MEAL-DOSE': { value: 45000 } } },
];

export const WIDGET_REGISTRY = {
  TimeSeriesPanel: {
    label: 'Time Series', icon: '📈', category: 'display', component: TimeSeriesPanel,
    defaultLayout: { w: 6, h: 4 }, minLayout: { w: 3, h: 3 },
    preview: 'component',
    sample: { config: { title: 'Time series', unit: 'mmol/L', color: '#22c55e' }, props: { seriesData: SAMPLE_TS, currentTime: 120, tMax: 220 } },
    configFields: [
      { key: 'color',           label: 'Line Color',            type: 'color' },
      { key: 'normalizeMax',    label: 'Normalize Max',         type: 'number' },
      { key: 'thresholdWarn',   label: 'Warn Threshold',        type: 'number' },
      { key: 'thresholdDanger', label: 'Danger Threshold',      type: 'number' },
      { key: 'yDomain',         label: 'Y Domain (JSON)',       type: 'json' },
      { key: 'referenceLines',  label: 'Reference Lines (JSON)', type: 'json' },
      { key: 'referenceAreas',  label: 'Reference Areas (JSON)', type: 'json' },
    ],
  },
  ScalarPanel: {
    label: 'Scalar', icon: '🔢', category: 'display', component: ScalarPanel,
    defaultLayout: { w: 3, h: 3 }, minLayout: { w: 2, h: 2 },
    preview: 'component',
    sample: { config: { title: 'Value', unit: 'mmol/L', decimals: 1 }, props: { value: 5.4 } },
    configFields: [
      { key: 'color',           label: 'Color',            type: 'color' },
      { key: 'decimals',        label: 'Decimal Places',   type: 'number' },
      { key: 'thresholdWarn',   label: 'Warn Threshold',   type: 'number' },
      { key: 'thresholdDanger', label: 'Danger Threshold', type: 'number' },
    ],
  },
  MetricSetPanel: {
    label: 'Metric Set', icon: '📊', category: 'display', component: MetricSetPanel,
    defaultLayout: { w: 6, h: 3 }, minLayout: { w: 3, h: 2 },
    preview: 'component',
    sample: {
      config: { title: 'Metrics', metrics: [
        { key: 'a', label: 'Glucose', unit: 'mmol/L', decimals: 1 },
        { key: 'b', label: 'Insulin', unit: 'mU/L', decimals: 1 },
        { key: 'c', label: 'HbA1c', unit: '%', decimals: 1 },
      ] },
      props: { data: { a: 5.4, b: 12.1, c: 5.6 } },
    },
    configFields: [
      { key: 'metrics', label: 'Metrics (JSON: [{key,label,unit,decimals}])', type: 'json' },
    ],
  },
  ClassificationPanel: {
    label: 'Classification', icon: '🏷️', category: 'display', component: ClassificationPanel,
    defaultLayout: { w: 4, h: 2 }, minLayout: { w: 2, h: 2 },
    preview: 'component',
    sample: {
      config: { title: 'Classification', levels: [
        { label: 'Normal', color: '#119C76' },
        { label: 'Elevated', color: '#E8A317' },
        { label: 'High', color: '#D72638' },
      ] },
      props: { data: { label: 'Elevated', confidence: '0.82' } },
    },
    configFields: [
      { key: 'levels', label: 'Levels (JSON: [{label,color,normalizedValue}])', type: 'json' },
    ],
  },
  DiagnosisStrip: {
    label: 'Diagnosis Strip', icon: '🩺', category: 'display', component: DiagnosisStrip,
    defaultLayout: { w: 12, h: 2 }, minLayout: { w: 4, h: 1 },
    preview: 'component',
    sample: { config: {}, props: {
      diagnoses: [{ name: 'IGT', present: true }, { name: 'T2D', present: false }],
      advices: [{ name: 'Reduce refined sugar' }],
    } },
    configFields: [],
  },
  BodyMapLayer: {
    label: 'Body Map', icon: '🫀', category: 'display', component: BodyMapLayer,
    defaultLayout: { w: 4, h: 5 }, minLayout: { w: 3, h: 4 },
    preview: 'bodymap',
    sample: { config: {
      svgKey: 'digestive',
      organMarkers: [
        { termCode: 'HDT-EDES-PLASMA-GLUCOSE', organGroupId: 'Liver & Gallbladder', labelPos: { x: 20, y: 28 }, labelSide: 'left', normalizeMax: 12, color: '#22c55e', unit: 'mmol/L', label: 'Plasma Glucose' },
      ],
    } },
    configFields: [
      { key: 'svgKey',       label: 'SVG System', type: 'select', options: ['digestive', 'circulatory', 'endocrine', 'muscle'] },
      { key: 'organMarkers', label: 'Organ Markers', type: 'organ_editor' },
    ],
  },
  TimeSeriesPlayback: {
    label: 'Playback', icon: '🎬', category: 'display', component: null,
    defaultLayout: { w: 12, h: 6 }, minLayout: { w: 6, h: 4 },
    preview: 'static', previewText: 'Playback: scrubber + auto-laid-out panels',
    configFields: [],
  },

  // ── Interactive control widgets (read/write the dashboard interaction context) ──
  CoefficientControlPanel: {
    label: 'Coefficient Control', icon: '🎚️', category: 'control', component: CoefficientControlPanel,
    defaultLayout: { w: 4, h: 5 }, minLayout: { w: 3, h: 3 }, needsInteraction: true,
    preview: 'control',
    configFields: [
      { key: 'controlStyle', label: 'Control style', type: 'select', options: ['auto', 'slider', 'input'] },
      { key: 'showRun',      label: 'Show run button', type: 'checkbox' },
      { key: 'submitLabel',  label: 'Run button label', type: 'text' },
      { key: 'params',       label: 'Fallback fields (JSON: [{key,label,min,max,step,decimals}])', type: 'json' },
    ],
  },
  ScenarioRunnerPanel: {
    label: 'Scenario Runner', icon: '▶️', category: 'control', component: ScenarioRunnerPanel,
    defaultLayout: { w: 4, h: 5 }, minLayout: { w: 3, h: 3 }, needsInteraction: true,
    preview: 'control',
    configFields: [
      { key: 'defaults', label: 'Input defaults (JSON: {termCode: value})', type: 'json' },
    ],
  },
  RunBrowserPanel: {
    label: 'Run Browser', icon: '🗂️', category: 'control', component: RunBrowserPanel,
    defaultLayout: { w: 3, h: 5 }, minLayout: { w: 2, h: 3 }, needsInteraction: true,
    preview: 'control',
    configFields: [
      { key: 'runType', label: 'Filter to run type', type: 'select', options: ['', 'auto_trigger', 'simulation', 'calibration'] },
    ],
  },
  FoodLogPanel: {
    label: 'Food Log', icon: '🍽️', category: 'control', component: FoodLogPanel,
    defaultLayout: { w: 4, h: 5 }, minLayout: { w: 3, h: 4 }, needsInteraction: true,
    preview: 'control',
    configFields: [],
  },
  OgttInputPanel: {
    label: 'OGTT Input', icon: '🧪', category: 'control', component: OgttInputPanel,
    defaultLayout: { w: 5, h: 8 }, minLayout: { w: 4, h: 5 }, needsInteraction: true,
    preview: 'control',
    configFields: [
      { key: 'defaults', label: 'Input defaults (JSON: {termCode: value})', type: 'json' },
    ],
  },
  MealSequencePanel: {
    label: 'Meal Sequence (What-If)', icon: '🍴', category: 'control', component: MealSequencePanel,
    defaultLayout: { w: 5, h: 8 }, minLayout: { w: 4, h: 5 }, needsInteraction: true,
    preview: 'control',
    configFields: [
      { key: 'defaults', label: 'Defaults (JSON: {meals:[{time,grams}], now_min})', type: 'json' },
    ],
  },
  PlaybackPanel: {
    label: 'Replay / Playback', icon: '🎬', category: 'control', component: PlaybackPanel,
    defaultLayout: { w: 12, h: 2 }, minLayout: { w: 4, h: 2 },
    preview: 'component',
    sample: { config: {}, props: { currentTime: 90, tMax: 240, playing: false } },
    configFields: [],
  },
};

// Metadata for an unknown component_key (defensive — keeps the builder usable if
// the DB catalog ever lists a key not in this registry).
export const FALLBACK_META = {
  label: '', icon: '📦', category: 'display', component: null,
  defaultLayout: { w: 4, h: 3 }, minLayout: { w: 2, h: 2 },
  preview: 'static', previewText: 'No preview', configFields: [],
};

export function getWidgetMeta(key) {
  return WIDGET_REGISTRY[key] ?? FALLBACK_META;
}
