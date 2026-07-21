import React from 'react';
import TimeSeriesPlayback from '../viz/panels/TimeSeriesPlayback';

// Thin adapter — delegates to TimeSeriesPlayback.
// Preserved for backward compatibility with existing callers.
export default function ExecutableOutputVisualizer({ data, graphsOnly = false }) {
  if (!data) return null;
  const outputs = data.outputs || data;
  const diagnoses = graphsOnly ? [] : (data.diagnoses || []);
  const advices   = graphsOnly ? [] : (data.advices   || []);
  return <TimeSeriesPlayback outputs={outputs} diagnoses={diagnoses} advices={advices} />;
}
