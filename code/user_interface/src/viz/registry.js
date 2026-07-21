/**
 * viz/registry.js — singleton visualization registry.
 *
 * Executables declare their output → panel/organ mappings here via side-effect imports.
 * Core visualization code reads from the registry instead of hardcoding configs.
 *
 * Usage:
 *   registry.registerMeasurement(termCode, MeasurementConfig)
 *   registry.registerOrganMarker(termCode, OrganMarkerConfig)
 *   registry.getMeasurement(termCode)   → MeasurementConfig | null
 *   registry.getOrganMarker(termCode)   → OrganMarkerConfig | null (first registered)
 *   registry.getAllMeasurements()       → MeasurementConfig[]
 *   registry.getAllOrganMarkers()       → OrganMarkerConfig[]
 */

class VizRegistry {
  constructor() {
    /** @type {Map<string, object>} termCode → MeasurementConfig */
    this._measurements = new Map();
    /** @type {Map<string, object[]>} termCode → OrganMarkerConfig[] */
    this._organMarkers = new Map();
  }

  /**
   * Register how a termCode should be visualized as a time-series chart.
   * @param {string} termCode  Primary key (HDT-CUSTOM or LOINC code)
   * @param {object} config    MeasurementConfig shape
   */
  registerMeasurement(termCode, config) {
    this._measurements.set(termCode, { ...config, termCode });
  }

  /**
   * Register which organ (SVG group) should be highlighted for this termCode.
   * Multiple calls with the same termCode add additional organ markers.
   * @param {string} termCode
   * @param {object} config  OrganMarkerConfig shape
   */
  registerOrganMarker(termCode, config) {
    const existing = this._organMarkers.get(termCode) ?? [];
    this._organMarkers.set(termCode, [...existing, { ...config, termCode }]);
  }

  /** @returns {object|null} */
  getMeasurement(termCode) {
    return this._measurements.get(termCode) ?? null;
  }

  /** @returns {object|null} First registered organ marker for this termCode */
  getOrganMarker(termCode) {
    return (this._organMarkers.get(termCode) ?? [])[0] ?? null;
  }

  /** @returns {object[]} All registered measurements */
  getAllMeasurements() {
    return [...this._measurements.values()];
  }

  /** @returns {object[]} All registered organ markers (all termCodes, all organs) */
  getAllOrganMarkers() {
    return [...this._organMarkers.values()].flat();
  }

  /**
   * Alias for registerMeasurement — accepts any displayType (timeseries, scalar,
   * classification, metric_set). Existing manifests using registerMeasurement continue
   * to work unchanged.
   */
  registerOutput(termCode, config) {
    this.registerMeasurement(termCode, config);
  }

  /**
   * Load a manifest exported by the Manifest Builder UI.
   * Accepts the parsed object or a JSON string.
   * @param {object|string} json  Manifest with { version: '1', outputs, organMarkers }
   */
  loadManifestJSON(json) {
    const manifest = typeof json === 'string' ? JSON.parse(json) : json;
    if (!manifest || manifest.version !== '1') {
      console.warn('[VizRegistry] loadManifestJSON: invalid manifest (expected version "1")');
      return;
    }
    (manifest.outputs ?? []).forEach(({ termCode, displayName, ...rest }) => {
      this.registerOutput(termCode, { title: displayName, ...rest });
    });
    (manifest.organMarkers ?? []).forEach(({ termCode, ...rest }) => {
      this.registerOrganMarker(termCode, rest);
    });
  }
}

const registry = new VizRegistry();
export default registry;
