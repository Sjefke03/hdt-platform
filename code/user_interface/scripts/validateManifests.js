// scripts/validateManifests.js — build-time validator for viz manifests.
// Scans src/viz/manifests/*.json and exits non-zero if any manifest is invalid.
// Wired into `npm run build` so invalid manifests break the build.
import { readFileSync, readdirSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join } from 'path';

const __dirname = dirname(fileURLToPath(import.meta.url));
const MANIFESTS_DIR = join(__dirname, '../src/viz/manifests');
const VALID_DISPLAY_TYPES = ['timeseries', 'scalar', 'metric_set', 'classification'];
const HEX_RE = /^#[0-9a-fA-F]{3,8}$/;

/**
 * Validate a parsed manifest object.
 * @param {object} manifest
 * @param {string} filename
 * @returns {string[]} Array of error messages (empty = valid)
 */
function validate(manifest, filename) {
  const errors = [];

  if (manifest.version !== '1') {
    errors.push(`version must be "1" (got ${JSON.stringify(manifest.version)})`);
  }

  if (!Array.isArray(manifest.outputs)) {
    errors.push('outputs must be an array');
    return errors; // can't continue without outputs
  }

  const seenTermCodes = new Set();

  manifest.outputs.forEach((output, i) => {
    const prefix = `outputs[${i}]`;

    if (!output.termCode || typeof output.termCode !== 'string') {
      errors.push(`${prefix}.termCode is required and must be a non-empty string`);
    } else {
      if (seenTermCodes.has(output.termCode)) {
        errors.push(`${prefix}.termCode "${output.termCode}" is duplicated in outputs`);
      }
      seenTermCodes.add(output.termCode);
    }

    if (!output.displayName || typeof output.displayName !== 'string') {
      errors.push(`${prefix}.displayName is required and must be a non-empty string`);
    }

    if (!VALID_DISPLAY_TYPES.includes(output.displayType)) {
      errors.push(
        `${prefix}.displayType must be one of [${VALID_DISPLAY_TYPES.join(', ')}] (got ${JSON.stringify(output.displayType)})`
      );
    }

    if (output.color !== undefined && !HEX_RE.test(output.color)) {
      errors.push(`${prefix}.color must be a hex color string (got ${JSON.stringify(output.color)})`);
    }

    if (output.priority !== undefined) {
      if (!Number.isInteger(output.priority) || output.priority <= 0) {
        errors.push(`${prefix}.priority must be a positive integer (got ${JSON.stringify(output.priority)})`);
      }
    }

    if (output.normalizeMax !== undefined) {
      if (typeof output.normalizeMax !== 'number' || output.normalizeMax <= 0) {
        errors.push(`${prefix}.normalizeMax must be a positive number (got ${JSON.stringify(output.normalizeMax)})`);
      }
    }

    if (output.thresholdWarn !== undefined && output.thresholdDanger !== undefined) {
      if (output.thresholdDanger <= output.thresholdWarn) {
        errors.push(
          `${prefix}.thresholdDanger (${output.thresholdDanger}) must be greater than thresholdWarn (${output.thresholdWarn})`
        );
      }
    }

    if (output.displayType === 'metric_set') {
      if (!Array.isArray(output.metrics) || output.metrics.length === 0) {
        errors.push(`${prefix}.metrics must be a non-empty array when displayType is "metric_set"`);
      } else {
        output.metrics.forEach((metric, j) => {
          if (!metric.key || typeof metric.key !== 'string') {
            errors.push(`${prefix}.metrics[${j}].key is required and must be a non-empty string`);
          }
          if (!metric.label || typeof metric.label !== 'string') {
            errors.push(`${prefix}.metrics[${j}].label is required and must be a non-empty string`);
          }
        });
      }
    }
  });

  if (!Array.isArray(manifest.organMarkers)) {
    errors.push('organMarkers must be an array');
    return errors;
  }

  manifest.organMarkers.forEach((marker, i) => {
    const prefix = `organMarkers[${i}]`;

    if (!marker.termCode || typeof marker.termCode !== 'string') {
      errors.push(`${prefix}.termCode is required and must be a non-empty string`);
    } else if (!seenTermCodes.has(marker.termCode)) {
      errors.push(`${prefix}.termCode "${marker.termCode}" does not match any output termCode`);
    }

    if (!marker.svgKey || typeof marker.svgKey !== 'string') {
      errors.push(`${prefix}.svgKey is required and must be a non-empty string`);
    }

    if (!marker.organGroupId || typeof marker.organGroupId !== 'string') {
      errors.push(`${prefix}.organGroupId is required and must be a non-empty string`);
    }

    if (
      !marker.labelPos ||
      typeof marker.labelPos !== 'object' ||
      typeof marker.labelPos.x !== 'number' ||
      typeof marker.labelPos.y !== 'number'
    ) {
      errors.push(`${prefix}.labelPos must be an object with numeric x and y`);
    }

    if (marker.labelSide !== 'left' && marker.labelSide !== 'right') {
      errors.push(`${prefix}.labelSide must be "left" or "right" (got ${JSON.stringify(marker.labelSide)})`);
    }

    if (marker.normalizeMax !== undefined) {
      if (typeof marker.normalizeMax !== 'number' || marker.normalizeMax <= 0) {
        errors.push(`${prefix}.normalizeMax must be a positive number (got ${JSON.stringify(marker.normalizeMax)})`);
      }
    }
  });

  return errors;
}

// ── Main ──────────────────────────────────────────────────────────────────────

const files = readdirSync(MANIFESTS_DIR).filter(f => f.endsWith('.json'));

if (files.length === 0) {
  console.log('No manifest JSON files found in', MANIFESTS_DIR);
  process.exit(0);
}

let anyErrors = false;

for (const filename of files) {
  const filepath = join(MANIFESTS_DIR, filename);
  let manifest;

  try {
    manifest = JSON.parse(readFileSync(filepath, 'utf-8'));
  } catch (err) {
    console.error(`✗ ${filename} — failed to parse JSON: ${err.message}`);
    anyErrors = true;
    continue;
  }

  const errors = validate(manifest, filename);
  const outputCount = Array.isArray(manifest.outputs) ? manifest.outputs.length : 0;
  const markerCount = Array.isArray(manifest.organMarkers) ? manifest.organMarkers.length : 0;

  if (errors.length === 0) {
    console.log(`✓ ${filename} — valid (${outputCount} outputs, ${markerCount} organMarkers)`);
  } else {
    console.error(`✗ ${filename} — ${errors.length} error(s):`);
    errors.forEach(e => console.error(`    • ${e}`));
    anyErrors = true;
  }
}

process.exit(anyErrors ? 1 : 0);
