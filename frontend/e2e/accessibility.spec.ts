// Automated accessibility checks (axe-core, WCAG 2.1 A/AA rules) on the main screens.
// Fails on any "serious" or "critical" violation. Automated tools find only a subset of
// issues; manual screen-reader and keyboard review is still required (docs/development/ACCESSIBILITY.md).
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';
import { registerApi, shipment, uid } from './helpers';

async function scan(page: Page, name: string) {
  const results = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  const blocking = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical');
  const summary = blocking.map((v) => `${v.id} (${v.impact}): ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
  expect(summary, `${name}: ${summary.join('\n')}`).toEqual([]);
}

test('Sign-in, registration and public tracking pages', async ({ page }) => {
  await page.goto('/#/');
  await expect(page.getByRole('button', { name: /sign in/i }).first()).toBeVisible();
  await scan(page, 'login');
  await page.goto('/#/register');
  await expect(page.getByLabel('Work email')).toBeVisible();
  await scan(page, 'register');
  await page.goto('/#/track');
  await page.waitForLoadState('networkidle');
  await scan(page, 'public tracking');
});

test('Staff workspace screens', async ({ page, context }) => {
  const { org } = await registerApi(context, `A11y E2E ${uid()}`);
  await shipment(context, `/api/v1/organizations/${org}`, 28.70, 77.10);
  for (const [route, heading] of [['live', 'Live operations'], ['shipments', 'Shipments'], ['dispatches', 'Dispatch'],
    ['customers', 'Customers'], ['billing', 'Billing'], ['analytics', 'Analytics'], ['insights', 'AI insights'],
    ['subscription', 'Plan & usage'], ['integrations', 'API & webhooks'], ['organization', 'Organization']] as const) {
    await page.goto(`/#/${route}`);
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
    await page.waitForLoadState('networkidle');
    await scan(page, `${route} (${heading})`);
  }
});
