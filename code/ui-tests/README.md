# HDT UI smoke tests

Playwright smoke tests that load **every screen** of both frontends and assert:

1. the app shell renders (`#root` is populated and the `.main-content` layout is visible), and
2. **no uncaught JS exceptions** occur while the screen renders.

Network/console errors (e.g. when the backend stack is not running) are
deliberately tolerated — these are smoke tests for the UI, not the API.

## Setup

```bash
cd code/ui-tests
npm install
npx playwright install chromium
```

## Run

```bash
npm test           # headless, starts the dev servers if not already running
npm run test:headed
npm run report     # open the last HTML report
```

The config (`playwright.config.js`) defines one project per app
(`user` → :5173, `management` → :5174) and a `webServer` block that starts each
app's `npm run dev` if it isn't already up (`reuseExistingServer`). For the most
realistic run, start the full platform first (`./start_demo.sh`) so API-backed
screens have data, then run the suite.

## Coverage

Routes mirror each app's `src/App.jsx`. When you add a route, add it to
`tests/user.spec.js` or `tests/management.spec.js`.
