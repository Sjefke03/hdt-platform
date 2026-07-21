// viz/manifests/edesManifest.js — loads the JSON manifest into the viz registry.
// Import this file as a side effect: import '../../viz/manifests/edesManifest';
import registry from '../registry';
import data from './edesManifest.json' with { type: 'json' };

registry.loadManifestJSON(data);
