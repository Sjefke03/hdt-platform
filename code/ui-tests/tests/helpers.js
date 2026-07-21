import { expect } from '@playwright/test';

// ── Live-e2e demo helpers ─────────────────────────────────────────────────────
// The demo specs drive REAL flows against the running, seeded stack (start_demo.sh
// brings up both UIs on 5173/5174 and the APIs proxied via /api). Unlike the smoke
// specs, they assert real data, so they self-skip when the backend is unreachable —
// `npm test` then still passes offline (only the smoke specs run).

// Probe the backend through the Vite dev-server proxy (baseURL + /api/...). Returns
// true only on a 2xx, so a wrong/down stack cleanly skips instead of hard-failing.
export async function backendUp(request, apiPath) {
  try {
    const res = await request.get(apiPath, { timeout: 8000 });
    return res.ok();
  } catch {
    return false;
  }
}

// Act as a specific user in the user UI: seed localStorage before the app boots so
// every screen mounts already scoped to that user (deterministic; no UI race).
export async function actAsUser(page, userId) {
  await page.addInitScript((id) => {
    try { localStorage.setItem('hdt_current_user', id); } catch { /* ignore */ }
  }, userId);
}

// Navigate to a route and assert the app shell mounted (the layout is present on
// every screen). Returns the collected uncaught page errors for optional assertion.
export async function gotoShell(page, route) {
  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(err));
  await page.goto(route, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('#root')).not.toBeEmpty();
  await expect(page.locator('.main-content').first()).toBeVisible({ timeout: 15_000 });
  return pageErrors;
}

// Poll a page-level predicate by reloading until it holds or the budget elapses.
// Used for asynchronous backend effects (a triggered run producing a nudge, etc.).
export async function pollReload(page, predicate, { tries = 8, waitMs = 4000 } = {}) {
  for (let i = 0; i < tries; i++) {
    if (await predicate()) return true;
    await page.waitForTimeout(waitMs);
    await page.reload({ waitUntil: 'domcontentloaded' });
  }
  return predicate();
}
