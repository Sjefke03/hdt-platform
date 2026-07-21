import { test, expect } from '@playwright/test';

// Shared smoke-test body. For each route: navigate, assert the app shell
// rendered (the sidebar/main layout is present on every screen), and assert no
// uncaught JS exceptions occurred. Network/console errors (e.g. backend down)
// are intentionally NOT treated as failures.
export function smokeSuite(appName, routes) {
  test.describe(`${appName} screens`, () => {
    for (const route of routes) {
      test(`renders ${route}`, async ({ page }) => {
        const pageErrors = [];
        page.on('pageerror', (err) => pageErrors.push(err));

        await page.goto(route, { waitUntil: 'domcontentloaded' });

        // App mounted and the layout shell is visible.
        await expect(page.locator('#root')).not.toBeEmpty();
        await expect(page.locator('.main-content').first()).toBeVisible({ timeout: 10_000 });

        // No uncaught exceptions while rendering this screen.
        expect(
          pageErrors,
          `Uncaught exception(s) on ${route}:\n${pageErrors.map((e) => e.message).join('\n')}`
        ).toHaveLength(0);
      });
    }
  });
}
