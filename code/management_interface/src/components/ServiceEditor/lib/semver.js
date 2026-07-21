// Minimal semver helpers for service version tags.

export function parseSemver(tag) {
  const m = /^(\d+)\.(\d+)\.(\d+)$/.exec(String(tag || '').trim());
  if (!m) return null;
  return { major: Number(m[1]), minor: Number(m[2]), patch: Number(m[3]) };
}

// bump('1.0.0', 'patch') → '1.0.1'. Returns null for non-semver tags so the
// caller can fall back to manual entry.
export function bump(tag, level = 'patch') {
  const v = parseSemver(tag);
  if (!v) return null;
  if (level === 'major') return `${v.major + 1}.0.0`;
  if (level === 'minor') return `${v.major}.${v.minor + 1}.0`;
  return `${v.major}.${v.minor}.${v.patch + 1}`;
}
