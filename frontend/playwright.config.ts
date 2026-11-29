// Browser tests. Run through scripts/run-e2e.ps1 (local) or CI, which start a server on a
// disposable PostgreSQL database (connected as the least-privilege runtime role) and set
// E2E_BASE_URL. Tests create their own accounts.
//
// Projects: desktop Chromium, Firefox and WebKit run every spec; the phone projects (Pixel 7 =
// Chromium engine, iPhone 14 = WebKit engine) run the phone-relevant scenarios.
// E2E_PROJECTS=chromium limits a run; E2E_BROWSER_CHANNEL=msedge uses installed Edge instead.
import { defineConfig, devices } from '@playwright/test';

const edge = process.env.E2E_BROWSER_CHANNEL === 'msedge';
const MOBILE = /Mobile shell|Courier offline|Courier app/;   // incl. the expired-session scenario
export default defineConfig({
  testDir: './e2e',
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'http://127.0.0.1:8031',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'], ...(edge ? { channel: 'msedge' } : {}) } },
    { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
    { name: 'webkit', use: { ...devices['Desktop Safari'] } },
    { name: 'mobile-chrome', use: { ...devices['Pixel 7'] }, grep: MOBILE },
    { name: 'mobile-safari', use: { ...devices['iPhone 14'] }, grep: MOBILE },
  ],
});
