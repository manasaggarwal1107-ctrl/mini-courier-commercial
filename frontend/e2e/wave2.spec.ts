// End-to-end browser scenarios (Wave 1 regressions + Wave 2 workflows). Every test provisions its own
// organizations and users through the public API, so no manually created accounts or local data are used.
import { expect, test } from '@playwright/test';
import { COURIER_CONTEXT, apiCall, expectNoConsoleErrors, fleet, inviteInto, registerApi, registerViaUi, shipment, uid, watchErrors } from './helpers';

test('Wave 1 regression: register with a company, reach operations screens and open the shipment form', async ({ page }) => {
  const errors = watchErrors(page);
  await registerViaUi(page, { company: `E2E Co ${uid()}` });
  await expect(page.getByRole('link', { name: 'Shipments', exact: true })).toBeVisible();
  await page.goto('/#/shipments');
  await page.getByRole('button', { name: 'New shipment' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.goto('/#/dispatches');
  await expect(page.getByRole('heading', { name: 'Dispatch' })).toBeVisible();
  await expectNoConsoleErrors(errors);
});

test('Route optimisation: plan real dispatch assignments, inspect, accept, live board and analytics', async ({ page, context }) => {
  const errors = watchErrors(page);
  const { org } = await registerApi(context, `Routing E2E ${uid()}`);
  const { O, dispatch } = await fleet(context, org!);
  for (const [lat, lon] of [[28.70, 77.10], [28.52, 77.30], [28.65, 77.35]]) await shipment(context, O, lat, lon);
  await page.goto('/#/route-plans');
  await page.getByRole('button', { name: 'New optimisation run' }).click();
  await page.getByRole('checkbox', { name: new RegExp(dispatch.reference) }).check();
  await page.getByRole('button', { name: /Select all/ }).click();
  await page.getByRole('button', { name: 'Optimise', exact: true }).click();
  await expect(page.getByRole('heading', { name: /Route plan #1/ })).toBeVisible();
  await expect(page.getByText('Baseline comparison')).toBeVisible();
  await expect(page.getByRole('img', { name: /Schematic plot/ })).toBeVisible();
  await expect(page.getByText('3/3')).toBeVisible();
  await page.getByRole('button', { name: 'Accept plan' }).click();
  await expect(page.getByText('Accepted').first()).toBeVisible();
  await page.goto(`/#/dispatches/${dispatch.id}`);
  await expect(page.getByText(/Plan #1/)).toBeVisible();
  await page.goto('/#/live');
  await expect(page.getByRole('heading', { name: 'Live operations' })).toBeVisible();
  await expect(page.getByText('Active dispatches', { exact: true })).toBeVisible();
  await page.goto('/#/analytics');
  await expect(page.getByText('Delivery success')).toBeVisible();
  await page.getByRole('tab', { name: 'Reports & exports' }).click();
  await expect(page.getByRole('button', { name: 'Download CSV' }).first()).toBeVisible();
  await expectNoConsoleErrors(errors);
});

test('Courier app: assignment-scoped run with pickup, proof of delivery, and public tracking', async ({ browser }) => {
  const ownerCtx = await browser.newContext();
  const courierCtx = await browser.newContext(COURIER_CONTEXT);
  const { org } = await registerApi(ownerCtx, `Courier E2E ${uid()}`);
  const courierUser = await registerApi(courierCtx);
  await inviteInto(ownerCtx, org!, courierCtx, courierUser.email, 'courier');
  const { O, depot, dispatch } = await fleet(ownerCtx, org!, courierUser.me.user.id);
  const s = await shipment(ownerCtx, O, 28.70, 77.10);
  const plan = await apiCall(ownerCtx, 'POST', `${O}/route-plans`, { dispatch_ids: [dispatch.id], shipment_ids: [s.id], depot_id: depot.id });
  await apiCall(ownerCtx, 'POST', `${O}/route-plans/${plan.id}/accept`, {});
  await apiCall(ownerCtx, 'POST', `${O}/dispatches/${dispatch.id}/transitions`, { status: 'assigned' });

  const page = await courierCtx.newPage();
  const errors = watchErrors(page);
  await page.goto('/#/');
  await expect(page.getByRole('heading', { name: 'My runs' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Shipments', exact: true })).toHaveCount(0);   // no org-wide visibility
  await page.getByText(dispatch.reference).click();
  await page.getByRole('button', { name: 'Start run' }).click();
  await page.getByRole('button', { name: 'Picked up' }).click();
  await expect(page.getByText('Completed').first()).toBeVisible();
  await page.getByRole('button', { name: 'Delivered…' }).click();
  await page.getByLabel('The recipient confirmed receipt').check();
  await page.getByRole('button', { name: 'Confirm delivery' }).click();
  await page.getByRole('button', { name: 'Return to depot & finish run' }).click();
  await expect(page.getByText('Completed', { exact: true }).first()).toBeVisible();
  await expectNoConsoleErrors(errors);

  const anon = await browser.newPage();
  await anon.goto(`/#/track/${s.tracking_number}`);
  await expect(anon.getByText('Delivered', { exact: true }).first()).toBeVisible();
  await expect(anon.getByText('Recipient')).toHaveCount(0);   // no personal data on the public page
  await ownerCtx.close(); await courierCtx.close(); await anon.close();
});

test('Customer portal and billing: invoice from a priced shipment, payment, portal visibility', async ({ browser }) => {
  const ownerCtx = await browser.newContext();
  const custCtx = await browser.newContext();
  const { org } = await registerApi(ownerCtx, `Billing E2E ${uid()}`);
  const O = `/api/v1/organizations/${org}`;
  const tax = await apiCall(ownerCtx, 'POST', `${O}/tax-rates`, { code: 'GST18', name: 'GST 18%', components: [{ name: 'CGST', rate_bps: 900 }, { name: 'SGST', rate_bps: 900 }] });
  await apiCall(ownerCtx, 'POST', `${O}/rate-cards`, { name: 'Express', service_type: 'express', currency: 'INR', base_fee_minor: 5000, per_step_minor: 2000, tax_rate_id: tax.id });
  const customer = await apiCall(ownerCtx, 'POST', `${O}/customers`, { name: `Acme ${uid()}`, currency: 'INR' });
  const s = await shipment(ownerCtx, O, 28.70, 77.10, { customer_id: customer.id });
  let invoice = await apiCall(ownerCtx, 'POST', `${O}/invoices`, { customer_id: customer.id });
  invoice = await apiCall(ownerCtx, 'POST', `${O}/invoices/${invoice.id}/issue`, {});

  const ownerPage = await ownerCtx.newPage();
  const errors = watchErrors(ownerPage);
  await ownerPage.goto(`/#/invoices/${invoice.id}`);
  await expect(ownerPage.getByRole('heading', { name: `Invoice ${invoice.number}` })).toBeVisible();
  await ownerPage.getByRole('button', { name: 'Record payment' }).click();
  await ownerPage.getByLabel('Amount (INR)').fill('50.00');
  await ownerPage.getByLabel(`Allocate to ${invoice.number}`).fill('50.00');
  await ownerPage.getByRole('button', { name: 'Record payment' }).last().click();
  await expect(ownerPage.getByText('Partially paid').first()).toBeVisible();
  await ownerPage.goto('/#/billing');
  await expect(ownerPage.getByText(invoice.number)).toBeVisible();

  const portalUser = await registerApi(custCtx);
  const inv = await apiCall(ownerCtx, 'POST', `${O}/customers/${customer.id}/invitations`, { email: portalUser.email, role: 'customer_admin' });
  const page = await custCtx.newPage();
  const perrors = watchErrors(page);
  await page.goto(inv.accept_path);
  await page.getByRole('button', { name: 'Accept invitation' }).click();
  await page.getByRole('button', { name: 'Open portal' }).click();
  await expect(page.getByRole('heading', { name: `Welcome, ${customer.name}` })).toBeVisible();
  await page.getByRole('link', { name: 'Invoices' }).click();
  await expect(page.getByText(invoice.number)).toBeVisible();
  await page.getByRole('link', { name: 'Shipments' }).click();
  await page.getByText(s.tracking_number).click();
  await expect(page.getByText('Tracking')).toBeVisible();
  await expect(page.getByRole('listitem').getByText('Shipment information received')).toBeVisible();
  await expectNoConsoleErrors(errors);
  await expectNoConsoleErrors(perrors);
  await ownerCtx.close(); await custCtx.close();
});
