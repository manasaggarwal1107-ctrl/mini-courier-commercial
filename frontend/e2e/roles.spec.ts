// Full-system audit: every staff role opens every page its navigation offers. A page must load
// without console errors and without a "could not load" state caused by calling an endpoint the
// role is not allowed to use (server-side authorization stays authoritative; the UI must match it).
import { expect, test } from '@playwright/test';
import { apiCall, inviteInto, registerApi, shipment, uid, watchErrors } from './helpers';

const ROLES = ['admin', 'operations_manager', 'dispatcher', 'finance_manager', 'viewer', 'courier'] as const;

test('every role can open every page in its own navigation without errors', async ({ browser }) => {
  test.setTimeout(300_000);
  const ownerCtx = await browser.newContext();
  const { org } = await registerApi(ownerCtx, `Roles E2E ${uid()}`);
  await shipment(ownerCtx, `/api/v1/organizations/${org}`, 28.7, 77.1);
  await apiCall(ownerCtx, 'POST', `/api/v1/organizations/${org}/subscription/plan`, { plan_code: 'business' });   // 7 members > trial seats
  const problems: string[] = [];
  for (const role of ROLES) {
    const ctx = await browser.newContext();
    const member = await registerApi(ctx);
    await inviteInto(ownerCtx, org!, ctx, member.email, role);
    if (role === 'courier') await apiCall(ownerCtx, 'POST', `/api/v1/organizations/${org}/couriers`, { full_name: 'Role Courier', user_id: member.me.user.id });
    const page = await ctx.newPage();
    const errors = watchErrors(page);
    const failed: string[] = [];
    page.on('response', (r) => { if (r.url().includes('/api/') && [403, 404, 500].includes(r.status())) failed.push(`${r.status()} ${new URL(r.url()).pathname}`); });
    await page.goto('/#/');
    await expect(page.locator('nav[aria-label="Main"]')).toBeVisible();
    const links = await page.locator('nav[aria-label="Main"] a').evaluateAll((as) => as.map((a) => a.getAttribute('href') ?? ''));
    for (const href of links) {
      failed.length = 0; errors.length = 0;
      await page.goto(`/${href}`);
      // Hash routes do not reload the document: wait for the lazy page chunk to render its heading
      // (or an error state), then for its data requests to settle.
      const headed = await page.locator('#main-content h1').first().waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await page.waitForLoadState('networkidle');
      await page.waitForTimeout(250);
      const alerts = (await page.getByRole('alert').allTextContents()).filter((t) => t.trim());
      const banner = await page.getByText(/Could not load|Your role does not allow/).count();
      if (!headed || alerts.length || failed.length || banner || errors.filter((e) => !/status of 40[34]/.test(e)).length) {
        problems.push(`${role} ${href}: ${headed ? '' : '[no page heading] '}${alerts.join(' / ')} ${[...new Set(failed)].join(', ')}${banner ? ' [error banner]' : ''} ${errors.join(' | ')}`);
      }
    }
    await ctx.close();
  }
  expect(problems, problems.join('\n')).toEqual([]);
  await ownerCtx.close();
});
