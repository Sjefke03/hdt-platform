// Shared threshold→colour resolver for display widgets.
// Returns a HEX colour (callers append alpha hex, e.g. `${c}14`, so this must
// not return a CSS var()). Warn/danger use the TU/e palette amber/scarlet.
export function resolveDisplayColor(config, value) {
  if (!config) return 'var(--primary-color)';
  if (config.thresholdDanger && value >= config.thresholdDanger) return '#D72638';
  if (config.thresholdWarn && value >= config.thresholdWarn) return '#E8A317';
  return config.color || 'var(--primary-color)';
}
