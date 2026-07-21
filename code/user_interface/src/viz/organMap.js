/**
 * viz/organMap.js — SNOMED-CT organ code → SVG <g id="..."> group name.
 *
 * Extend this table as more SVGs with named groups are added to the platform.
 * The SVG group names must exactly match the `id` attributes in the anatomy SVG files.
 */
export const SNOMED_TO_SVG_GROUP = {
  '10200004': 'Liver & Gallbladder',  // Liver
  '15776009': 'Small Intestine',      // Pancreatic islets (approximate)
  '51185008': 'Pancreas',             // Pancreas
  '64033007': 'Kidneys',              // Kidney
  '30848002': 'Small Intestine',      // Duodenum
  '80891009': 'Heart',                // Heart
};
