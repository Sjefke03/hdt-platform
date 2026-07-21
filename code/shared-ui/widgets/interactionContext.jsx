import React, { createContext, useContext } from 'react';

// Shared interaction context for the interactive dashboard widgets. The user app
// supplies the real value (run cases, input draft, fitted params, executable runs) via
// its DashboardInteractionProvider; the management Dashboard Builder supplies a
// mock value so the very same widgets render a realistic — but inert — preview.
//
// Widgets read it through useWidgetInteraction(), which falls back to safe no-op
// defaults when no provider is mounted, so a widget rendered standalone still
// shows an empty state instead of crashing or returning null.

const noop = () => {};

export const DEFAULT_INTERACTION = {
  modelId: null, userId: 'user-001', serviceId: null,
  runs: [], selectedRunId: null, viewMode: 'history', liveRunId: null,
  selectRun: noop, refreshRuns: noop,
  outputs: {}, diagnoses: [], advices: [], hasResult: false,
  draft: {}, setDraftField: noop, patchDraft: noop, resetDraft: noop,
  fittedParams: null, setFittedParams: noop, refreshParams: noop,
  serviceTerms: [],
  running: false, runError: null, runSimulation: noop, runScenario: noop,
};

const WidgetInteractionContext = createContext(null);

export function WidgetInteractionProvider({ value, children }) {
  return (
    <WidgetInteractionContext.Provider value={value}>
      {children}
    </WidgetInteractionContext.Provider>
  );
}

// Returns the provided interaction value, or safe no-op defaults when no provider
// is mounted (previews / standalone renders degrade gracefully).
export function useWidgetInteraction() {
  return useContext(WidgetInteractionContext) ?? DEFAULT_INTERACTION;
}

export { WidgetInteractionContext };
