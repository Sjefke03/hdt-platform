// Linear interpolation of a value series onto an arbitrary timestamp.
// Single source for the time-series widgets and the playback/visualizer
// components (previously duplicated verbatim in four places).
export function interpolateAt(timestamps, values, t) {
  if (!timestamps || !values || !timestamps.length) return 0;
  if (t <= timestamps[0]) return values[0];
  if (t >= timestamps[timestamps.length - 1]) return values[values.length - 1];
  let lo = 0;
  for (let i = 0; i < timestamps.length - 1; i++) {
    if (timestamps[i] <= t && t <= timestamps[i + 1]) { lo = i; break; }
  }
  const frac = (t - timestamps[lo]) / (timestamps[lo + 1] - timestamps[lo]);
  return values[lo] + frac * (values[lo + 1] - values[lo]);
}
