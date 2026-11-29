// Final-wave browser scenarios: shell accessibility/navigation, courier offline sync on a phone
// viewport, AI insights, plan & usage, API keys. Every test provisions its own data via the API.
import { expect, test } from '@playwright/test';
import { COURIER_CONTEXT, PASSWORD, apiCall, expectNoConsoleErrors, fleet, inviteInto, registerApi, shipment, uid, watchErrors } from './helpers';

test('Shell: skip link, keyboard focus, page filter and role-aware navigation', async ({ page, context, browserName }) => {
  const errors = watchErrors(page);
  await registerApi(context, `Shell E2E ${uid()}`);
  await page.goto('/#/');
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
  const skip = page.getByRole('link', { name: 'Skip to content' });
  if (browserName === 'webkit') {
    // Safari's default keyboard model does not Tab to links, and Playwright's Windows WebKit build
    // ignores Option+Tab, so Tab order cannot be asserted here; activation still is.
    test.info().annotations.push({ type: 'limitation', description: 'WebKit: Tab-to-link order not automatable on this platform' });
    await skip.focus();
  } else {
    await page.keyboard.press('Tab');
  }
  await expect(skip).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('#main-content')).toBeFocused();
  await page.getByLabel('Find a page').fill('ship');
  await expect(page.getByRole('link', { name: 'Shipments', exact: true })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Vehicles', exact: true })).toHaveCount(0);
  await page.getByLabel('Find a page').fill('');
  await page.getByRole('link', { name: 'AI insights' }).click();
  await expect(page.getByRole('heading', { name: 'AI insights' })).toBeVisible();
  await page.getByRole('tab', { name: 'ETA risk' }).focus();
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('tab', { name: 'Ask a question' })).toHaveAttribute('aria-selected', 'true');
  await expectNoConsoleErrors(errors);
});

test('Mobile shell: navigation drawer opens from the menu button and closes with Escape', async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  await registerApi(ctx, `Mobile E2E ${uid()}`);
  const page = await ctx.newPage();
  await page.goto('/#/');
  const menu = page.getByRole('button', { name: 'Open navigation' });
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
  await menu.click();
  await expect(menu).toHaveAttribute('aria-expanded', 'true');
  await page.keyboard.press('Escape');
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
  await expect(menu).toBeFocused();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);                       // no horizontal page scroll at phone width
  await ctx.close();
});

test('Courier offline: actions queue on the phone, survive a reload and sync idempotently', async ({ browser }) => {
  const ownerCtx = await browser.newContext();
  const courierCtx = await browser.newContext({ ...COURIER_CONTEXT, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const { org } = await registerApi(ownerCtx, `Offline E2E ${uid()}`);
  const courierUser = await registerApi(courierCtx);
  await inviteInto(ownerCtx, org!, courierCtx, courierUser.email, 'courier');
  const { O, depot, dispatch } = await fleet(ownerCtx, org!, courierUser.me.user.id);
  const s = await shipment(ownerCtx, O, 28.70, 77.10);
  const plan = await apiCall(ownerCtx, 'POST', `${O}/route-plans`, { dispatch_ids: [dispatch.id], shipment_ids: [s.id], depot_id: depot.id });
  await apiCall(ownerCtx, 'POST', `${O}/route-plans/${plan.id}/accept`, {});
  await apiCall(ownerCtx, 'POST', `${O}/dispatches/${dispatch.id}/transitions`, { status: 'assigned' });

  const page = await courierCtx.newPage();
  const errors = watchErrors(page);
  await page.goto(`/#/my-runs/${dispatch.id}`);
  await page.getByRole('button', { name: 'Start run' }).click();
  await expect(page.getByRole('button', { name: 'Picked up' })).toBeVisible();

  await courierCtx.setOffline(true);
  await page.getByRole('button', { name: 'Picked up' }).click();
  await expect(page.getByText('waiting to sync').first()).toBeVisible();
  await expect(page.getByText(/You are offline/)).toHaveCount(1);
  const queued = await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('mc-offline-queue:'))
    .map((k) => JSON.parse(localStorage.getItem(k) ?? '{}').pending?.length ?? 0).reduce((a, b) => a + b, 0));
  expect(queued).toBe(1);
  // Server has not seen it yet.
  const before = await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`);
  expect(before.items.filter((e: { event_type: string }) => e.event_type === 'pickup_completed')).toHaveLength(0);

  await courierCtx.setOffline(false);
  await page.reload();                                          // the queue survives a reload
  // Wait for the rendered run page first: right after a reload nothing is on screen, so "no
  // 'waiting to sync' text" would pass vacuously. A failed first attempt after reconnecting puts the
  // queue into its bounded backoff (5 s) and the screen retries on its 15 s timer, hence the window.
  await expect(page.getByRole('heading', { name: new RegExp(`Run ${dispatch.reference}`) })).toBeVisible();
  await expect.poll(async () => (await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`)).items
    .filter((e: { event_type: string }) => e.event_type === 'pickup_completed').length, { timeout: 45_000 }).toBe(1);
  await expect(page.getByText('waiting to sync')).toHaveCount(0, { timeout: 30_000 });
  const after = await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`);
  expect(after.items.filter((e: { event_type: string }) => e.event_type === 'pickup_completed')).toHaveLength(1);   // exactly once
  await expectNoConsoleErrors(errors.filter((e) => !/ERR_INTERNET_DISCONNECTED|Failed to fetch|NetworkError|Load failed|network|access control checks/i.test(e)));
  await ownerCtx.close(); await courierCtx.close();
});

test('Courier offline + expired session: queued action survives, sign-in resumes, applied exactly once', async ({ browser }) => {
  const ownerCtx = await browser.newContext();
  const courierCtx = await browser.newContext({ ...COURIER_CONTEXT, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const { org } = await registerApi(ownerCtx, `Reauth E2E ${uid()}`);
  const courierUser = await registerApi(courierCtx);
  await inviteInto(ownerCtx, org!, courierCtx, courierUser.email, 'courier');
  const { O, depot, dispatch } = await fleet(ownerCtx, org!, courierUser.me.user.id);
  const s = await shipment(ownerCtx, O, 28.70, 77.10);
  const plan = await apiCall(ownerCtx, 'POST', `${O}/route-plans`, { dispatch_ids: [dispatch.id], shipment_ids: [s.id], depot_id: depot.id });
  await apiCall(ownerCtx, 'POST', `${O}/route-plans/${plan.id}/accept`, {});
  await apiCall(ownerCtx, 'POST', `${O}/dispatches/${dispatch.id}/transitions`, { status: 'assigned' });

  const page = await courierCtx.newPage();
  await page.goto(`/#/my-runs/${dispatch.id}`);
  await page.getByRole('button', { name: 'Start run' }).click();
  await expect(page.getByRole('button', { name: 'Picked up' })).toBeVisible();
  await courierCtx.setOffline(true);
  await page.getByRole('button', { name: 'Picked up' }).click();
  await expect(page.getByText('waiting to sync').first()).toBeVisible();

  // The session expires while the phone is offline (revoked from another device).
  const elsewhere = await browser.newContext();
  const login = await elsewhere.request.post('/api/v1/auth/login', { data: { email: courierUser.email, password: PASSWORD } });
  expect(login.status()).toBe(200);
  await apiCall(elsewhere, 'POST', '/api/v1/auth/logout-all', {});
  await elsewhere.close();

  await courierCtx.setOffline(false);
  // Upload gets 401, the silent refresh fails, the app asks the courier to sign in again.
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible({ timeout: 30_000 });
  const pending = await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('mc-offline-queue:'))
    .map((k) => JSON.parse(localStorage.getItem(k) ?? '{}')).map((q) => ({ n: q.pending?.length ?? 0, c: q.conflicts?.length ?? 0 })));
  expect(pending.reduce((a, q) => a + q.n, 0)).toBe(1);                          // still queued
  expect(pending.reduce((a, q) => a + q.c, 0)).toBe(0);                          // not a conflict
  const before = await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`);
  expect(before.items.filter((e: { event_type: string }) => e.event_type === 'pickup_completed')).toHaveLength(0);

  await page.getByLabel('Email').fill(courierUser.email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', { name: 'Sign in' }).click();
  // The app returns to the same route by itself once signed in (no reload: a reload would cancel the
  // in-flight sign-in on WebKit). Assert the run page is really back before checking the sync state,
  // so "nothing waiting" cannot pass merely because the sign-in form is showing.
  await expect(page.getByRole('heading', { name: new RegExp(`Run ${dispatch.reference}`) })).toBeVisible({ timeout: 30_000 });
  await expect.poll(async () => (await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`)).items
    .filter((e: { event_type: string }) => e.event_type === 'pickup_completed').length, { timeout: 45_000 }).toBe(1);
  await expect(page.getByText('waiting to sync')).toHaveCount(0, { timeout: 30_000 });
  const after = await apiCall(ownerCtx, 'GET', `${O}/dispatches/${dispatch.id}/timeline`);
  expect(after.items.filter((e: { event_type: string }) => e.event_type === 'pickup_completed')).toHaveLength(1);
  await ownerCtx.close(); await courierCtx.close();
});

test('AI insights answer approved questions with definitions and decline others', async ({ page, context }) => {
  const errors = watchErrors(page);
  const { org } = await registerApi(context, `Insights E2E ${uid()}`);
  await shipment(context, `/api/v1/organizations/${org}`, 28.70, 77.10);
  await page.goto('/#/insights');
  await page.getByRole('tab', { name: 'Ask a question' }).click();
  await page.getByLabel('Question', { exact: true }).fill('How many shipments were created this month?');
  await page.getByRole('button', { name: 'Ask' }).click();
  await expect(page.getByText('Definition:')).toBeVisible();
  await expect(page.getByText('1', { exact: true })).toBeVisible();
  await page.getByLabel('Question', { exact: true }).fill('Tell me a joke about trucks');
  await page.getByRole('button', { name: 'Ask' }).click();
  await expect(page.getByText('not one of the approved analytics questions')).toBeVisible();
  await page.getByRole('tab', { name: 'Audit trail' }).click();
  await expect(page.getByRole('cell', { name: 'Analytics question' }).first()).toBeVisible();
  await expectNoConsoleErrors(errors);
});

test('Plan & usage and API keys: limits visible, key secret shown once, works for the API only', async ({ page, context }) => {
  const errors = watchErrors(page);
  const { org } = await registerApi(context, `Plan E2E ${uid()}`);
  await page.goto('/#/subscription');
  await expect(page.getByText('Trial', { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/No live payment gateway/)).toBeVisible();
  await expect(page.getByRole('cell', { name: 'Professional' })).toBeVisible();
  await page.goto('/#/integrations');
  await page.getByRole('button', { name: 'New key' }).click();
  await page.getByLabel('Name').fill('ERP');
  await page.getByRole('button', { name: 'Create key' }).click();
  const secret = (await page.getByTestId('one-time-secret').textContent())!.trim();
  expect(secret.startsWith('mck_')).toBeTruthy();
  const res = await context.request.get(`/api/v1/organizations/${org}/shipments`, { headers: { Authorization: `Bearer ${secret}` } });
  expect(res.status()).toBe(200);
  const denied = await context.request.get('/api/v1/auth/me', { headers: { Authorization: `Bearer ${secret}` } });
  expect(denied.status()).toBe(401);
  await page.getByRole('button', { name: 'Close dialog' }).click();
  await expect(page.getByText(secret)).toHaveCount(0);
  await expectNoConsoleErrors(errors);
});
