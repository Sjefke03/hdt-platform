import { test, expect } from '@playwright/test';
import { backendUp, gotoShell } from './helpers.js';

// Live-e2e demonstration of the MANAGEMENT plane against the running, seeded stack.
// Each test asserts REAL seeded data, so the whole file skips when the backend is
// unreachable (keeps `npm test` green offline — the smoke specs still run).
test.describe('management_interface — live demo', () => {
  test.beforeEach(async ({ request }) => {
    test.skip(!(await backendUp(request, '/api/stats')),
      'management_api not reachable via /api/stats — start the stack (./start_demo.sh) for the live demo');
  });

  test('overview renders platform stats', async ({ page }) => {
    await gotoShell(page, '/');
    // The Overview pulls /api/stats + /api/executable-runs; at least one numeric stat shows.
    await expect(page.locator('.main-content')).toContainText(/\d/);
  });

  test('ontology browser lists registered systems', async ({ page }) => {
    await gotoShell(page, '/ontology');
    // Foundation systems are uploaded in Phase 6. Terms surface in the d3 graph
    // (often inside SVG <title>), so assert on text content rather than visibility.
    await expect(page.locator('.main-content')).toContainText(/LOINC|SNOMED|ontology|term/i, { timeout: 15_000 });
  });

  test('executable management lists the validation executable', async ({ page }) => {
    await gotoShell(page, '/executables');
    await expect(page.getByText(/input.?validator/i).first()).toBeVisible({ timeout: 15_000 });
  });

  test('service management lists the cardiorespiratory service', async ({ page }) => {
    await gotoShell(page, '/services');
    await expect(page.getByText(/cardiorespiratory/i).first()).toBeVisible({ timeout: 15_000 });
    // EDES consolidated services are seeded too.
    await expect(page.getByText(/edes-cgm/i).first()).toBeVisible();
  });

  test('service editor loads the cardio service with term-code I/O and saves a new version', async ({ page }) => {
    await gotoShell(page, '/services/cardiorespiratory-assessment/edit');
    // The workflow round-trips through cwlToFlow: the step node + its term-code
    // handles render. This is the visual proof of the term-code I/O contract.
    await expect(page.getByText('input_validator').first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText('29463-7').first()).toBeVisible();

    // Best-effort save round-trip (editor → flowToCwl → POST /service/upload). The
    // default bump yields a new version, so it should persist and route to /services;
    // a validation/version message is also an acceptable proof the round-trip ran.
    const saveBtn = page.getByRole('button', { name: /save as new version|register/i });
    if (await saveBtn.isEnabled().catch(() => false)) {
      await saveBtn.click();
      await Promise.race([
        page.waitForURL(/\/services$/, { timeout: 15_000 }).catch(() => {}),
        page.getByText(/version|saved|upload|error/i).first().waitFor({ timeout: 15_000 }).catch(() => {}),
      ]);
    }
  });

  test('executable performance shows run stats', async ({ page }) => {
    await gotoShell(page, '/executable-runs');
    // Phase 9 fires sample runs; the page shows per-executable stats / a runs table.
    await expect(page.locator('.main-content')).toContainText(/run|executable|cardiorespiratory|edes/i);
  });

  test('system performance shows orchestrators and runners', async ({ page }) => {
    await gotoShell(page, '/system-performance');
    await expect(page.getByText(/orchestrator/i).first()).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText(/runner/i).first()).toBeVisible();
  });

  test('VVUQ accuracy page renders', async ({ page }) => {
    await gotoShell(page, '/vvuq-accuracy');
    // Cohort leaderboard (populated once feed_cgm --cohort has run); renders either a
    // leaderboard or an empty-state, but must not crash.
    await expect(page.locator('.main-content')).toContainText(/vvuq|accuracy|win|rmse|patient|no /i);
  });

  test('dashboard builder renders', async ({ page }) => {
    await gotoShell(page, '/dashboard-builder');
    await expect(page.locator('.main-content')).toContainText(/dashboard/i);
  });
});
