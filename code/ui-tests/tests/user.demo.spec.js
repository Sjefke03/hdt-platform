import { test, expect } from '@playwright/test';
import { backendUp, actAsUser, gotoShell } from './helpers.js';

// Live-e2e demonstration of the USER plane against the running, seeded stack.
// Headline: the notification fix — a heart-rate-triggered cardiorespiratory run
// emits a body-weight nudge that shows on the Notifications page.
test.describe('user_interface — live demo', () => {
  test.beforeEach(async ({ page, request }) => {
    test.skip(!(await backendUp(request, '/api/users')),
      'user_api not reachable via /api/users — start the stack (./start_demo.sh) for the live demo');
    await actAsUser(page, 'user-001');
  });

  test('user switcher lists the cohort and switches user', async ({ page }) => {
    await gotoShell(page, '/');
    // The sidebar may render as a collapsed rail (switcher = just an avatar); pin it
    // open so the full switcher control is shown.
    const pin = page.getByRole('button', { name: /pin sidebar open/i });
    if (await pin.count()) await pin.click().catch(() => {});
    // The switcher button's accessible name is the current user's label, so target
    // it by its title attribute instead.
    await page.getByTitle('Switch user').click();
    const listbox = page.getByRole('listbox');
    await expect(listbox).toBeVisible();
    await expect(listbox.getByRole('option').first()).toBeVisible();

    // If the cohort was fed (user-002..006), switch to user-002 and confirm it sticks.
    const second = listbox.getByRole('option', { name: /user-002/ });
    if (await second.count()) {
      await second.click();
      await expect(page.getByTitle('Switch user')).toContainText(/user-002/);
    }
  });

  test('dashboard renders for the current user', async ({ page }) => {
    await gotoShell(page, '/');
    await expect(page.locator('.main-content')).toContainText(/\w/);
  });

  test('services page lists the enrolled cardiorespiratory service', async ({ page }) => {
    await gotoShell(page, '/services');
    await expect(page.getByText(/cardiorespiratory/i).first()).toBeVisible({ timeout: 15_000 });
  });

  test('data upload submits an observation', async ({ page }) => {
    await gotoShell(page, '/data');
    const enter = page.getByRole('button', { name: 'Enter' });
    // user-001 is enrolled, so input-term rows exist; guard anyway.
    if (!(await enter.count())) test.skip(true, 'no input terms for this user');
    // Prefer the heart-rate row (the cardiorespiratory trigger); fall back to the first term.
    const hrRow = page.locator('div')
      .filter({ hasText: /Heart Rate/ })
      .filter({ has: page.getByRole('button', { name: 'Enter' }) })
      .last();
    const target = (await hrRow.count()) ? hrRow.getByRole('button', { name: 'Enter' }) : enter.first();
    await target.click();

    const modal = page.locator('.glass-panel');
    await expect(modal).toBeVisible();
    await modal.getByRole('spinbutton').first().fill('72');
    await modal.getByRole('button', { name: /submit/i }).click();
    await expect(page.getByText(/saved|triggered/i).first()).toBeVisible({ timeout: 15_000 });
  });

  test('notifications page shows the body-weight nudge (the fix)', async ({ page }) => {
    // The Phase-9 cardiorespiratory run (weight 82 > 75) fired the THRESHOLD_GT
    // notifiable on 29463-7 → a persisted nudge (created during seeding, before this
    // run), so it is present on first load.
    await gotoShell(page, '/nudges');
    await expect(page.getByText(/body weight is above 75/i).first())
      .toBeVisible({ timeout: 20_000 });
  });

  test('notification preferences modal lists and toggles the body-weight notifiable', async ({ page }) => {
    await gotoShell(page, '/services');
    const card = page.locator('div')
      .filter({ hasText: /cardiorespiratory/i })
      .filter({ has: page.getByRole('button', { name: /notifications/i }) })
      .last();
    await card.getByRole('button', { name: /notifications/i }).click();

    const notifRow = page.locator('label').filter({ hasText: /body weight/i });
    await expect(notifRow.first()).toBeVisible({ timeout: 15_000 });
    const box = notifRow.first().getByRole('checkbox');
    const before = await box.isChecked();
    await box.click();
    await expect(box).toBeChecked({ checked: !before });
  });

  test('VVUQ prediction-accuracy page renders for the user', async ({ page }) => {
    await gotoShell(page, '/prediction-accuracy');
    await expect(page.locator('.main-content'))
      .toContainText(/vvuq|prediction|accuracy|tournament|rmse|method|glucose|no /i);
  });
});
