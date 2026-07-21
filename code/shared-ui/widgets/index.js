// Shared widget library. Display widgets are pure (no app context); interactive
// control widgets read the shared WidgetInteractionContext, which the user app
// fills with live state and the management Dashboard Builder fills with a mock.
export { default as WidgetBase } from './WidgetBase.jsx';
export { default as ScalarPanel } from './ScalarPanel.jsx';
export { default as TimeSeriesPanel } from './TimeSeriesPanel.jsx';
export { default as MetricSetPanel } from './MetricSetPanel.jsx';
export { default as ClassificationPanel } from './ClassificationPanel.jsx';
export { default as DiagnosisStrip } from './DiagnosisStrip.jsx';
export { default as BodyMapLayer } from './BodyMapLayer.jsx';
export { resolveDisplayColor } from './displayColor.js';
export { interpolateAt } from './interpolate.js';
export { evaluateRules, sourceValueAt, conditionMatches, ruleRenderKey } from './ruleEval.js';

// VVUQ prediction-accuracy widgets (shared by the user page + the management cohort page)
export { default as PredictionTournamentPanel } from './PredictionTournamentPanel.jsx';
export { default as PredictionOverlayPanel, buildOverlayRows } from './PredictionOverlayPanel.jsx';
export { ErrorBar, CoveragePill, PredictionLegend } from './PredictionBits.jsx';
export { C as PREDICTION_COLORS, MONO, serviceName, fmtClock, fmtDay, num } from './predictionFormat.js';

// Interactive control widgets
export { default as CoefficientControlPanel } from './CoefficientControlPanel.jsx';
export { default as ScenarioRunnerPanel } from './ScenarioRunnerPanel.jsx';
export { default as RunBrowserPanel } from './RunBrowserPanel.jsx';
export { default as FoodLogPanel } from './FoodLogPanel.jsx';
export { default as OgttInputPanel } from './OgttInputPanel.jsx';
export { default as MealSequencePanel } from './MealSequencePanel.jsx';
export { default as PlaybackPanel } from './PlaybackPanel.jsx';

// Interaction context (provider lives in the user app; builder supplies a mock)
export {
  WidgetInteractionProvider, useWidgetInteraction,
  WidgetInteractionContext, DEFAULT_INTERACTION,
} from './interactionContext.jsx';

// Generic ontology-driven input layer
export { INPUT_REGISTRY, RENDERABLE_INPUT_TYPES, buildInputs } from './inputRegistry.jsx';

// Widget metadata registry (palette/config/sizes/previews)
export {
  WIDGET_REGISTRY, getWidgetMeta, FALLBACK_META,
  SAMPLE_SERVICE_TERMS, SAMPLE_RUNS,
} from './registry.jsx';
