import { defineConfig, devices } from '@playwright/test';

// Override with USER_URL / MGMT_URL to point at non-default dev servers.
const USER_URL = process.env.USER_URL || 'http://localhost:5173';
const MGMT_URL = process.env.MGMT_URL || 'http://localhost:5174';

// Tests for both HDT frontends. Each project targets one dev server and runs two
// specs: a *.spec.js SMOKE suite (every route renders with no uncaught exceptions;
// API/network failures tolerated, so it passes with or without a backend) and a
// *.demo.spec.js LIVE-E2E suite that drives real flows against the running, seeded
// stack and self-skips when the backend is unreachable. The webServer blocks start
// the dev servers if not already running (reuseExistingServer), so against a stack
// brought up by ./start_demo.sh the demo suite reuses the docker UIs on 5173/5174.
export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  // One retry absorbs transient flakiness when running live against a busy stack
  // (e.g. a brief ERR_CONNECTION_RESET while the host is saturated by executable runs).
  // Deterministic failures still fail on the retry, so real bugs are not masked.
  retries: 1,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'user',
      testMatch: [/user\.spec\.js/, /user\.demo\.spec\.js/],
      use: { ...devices['Desktop Chrome'], baseURL: USER_URL },
    },
    {
      name: 'management',
      testMatch: [/management\.spec\.js/, /management\.demo\.spec\.js/],
      use: { ...devices['Desktop Chrome'], baseURL: MGMT_URL },
    },
  ],
  webServer: [
    {
      command: 'npm run dev',
      cwd: '../user_interface',
      url: USER_URL,
      reuseExistingServer: true,
      timeout: 120_000,
    },
    {
      command: 'npm run dev',
      cwd: '../management_interface',
      url: MGMT_URL,
      reuseExistingServer: true,
      timeout: 120_000,
    },
  ],
});
