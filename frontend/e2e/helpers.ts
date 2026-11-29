import { expect, type APIRequestContext, type BrowserContext, type Page } from '@playwright/test';

export const PASSWORD = 'correct horse battery 9 e2e';
export const uid = () => Math.random().toString(36).slice(2, 10);

/** Authenticated JSON API calls that share the browser context's session cookies. */
export async function apiCall<T = any>(ctx: BrowserContext, method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<T> {
  const cookies = await ctx.cookies();
  const csrf = cookies.find((c) => c.name === 'mc_csrf')?.value;
  const request: APIRequestContext = ctx.request;
  const send = () => request.fetch(path, { method, data: body, headers: { ...(csrf ? { 'X-CSRF-Token': csrf } : {}), ...headers } });
  let res;
  for (let attempt = 1; ; attempt++) {
    try { res = await send(); break; } catch (e) {
      // Only idempotent GETs are retried, and only on transient local socket resets (test infrastructure).
      if (method !== 'GET' || attempt >= 3 || !/ECONNRESET|socket hang up/.test(String(e))) throw e;
    }
  }
  const text = await res.text();
  if (!res.ok()) throw new Error(`${method} ${path} -> ${res.status()}: ${text}`);
  return (text ? JSON.parse(text) : null) as T;
}

export async function registerViaUi(page: Page, opts: { company?: string; name?: string } = {}) {
  const email = `e2e-${uid()}@example.test`;
  await page.goto('/#/register');
  await page.getByLabel('Full name').fill(opts.name ?? 'E2E User');
  await page.getByLabel('Work email').fill(email);
  await page.getByLabel('Password').fill(PASSWORD);
  if (opts.company) await page.getByLabel('Company name').fill(opts.company);
  await page.getByRole('button', { name: 'Create account' }).click();
  return email;
}

export async function me(ctx: BrowserContext) {
  return apiCall(ctx, 'GET', '/api/v1/auth/me');
}

export const located = (lat: number, lon: number, extra: Record<string, unknown> = {}) => ({
  contact_name: 'E2E Contact', phone: '+91 98100 00000', line1: '12 MG Road', city: 'Delhi', country_code: 'IN',
  latitude: lat.toFixed(6), longitude: lon.toFixed(6), ...extra,
});

export async function expectNoConsoleErrors(errors: string[]) {
  expect(errors.filter((e) => !e.includes('favicon') && !/status of 4\d\d/.test(e))).toEqual([]);
}

export function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  return errors;
}

// Couriers may share device location with the same-origin app; grant it so the flow is deterministic.
export const COURIER_CONTEXT = { permissions: ['geolocation'], geolocation: { latitude: 28.7001, longitude: 77.1001 } };

export async function registerApi(ctx: BrowserContext, company?: string) {
  const email = `e2e-${uid()}@example.test`;
  const body: Record<string, string> = { email, full_name: `User ${uid()}`, password: PASSWORD };
  if (company) body.organization_name = company;
  const res = await ctx.request.post('/api/v1/auth/register', { data: body });
  expect(res.status(), await res.text()).toBe(201);
  const me = await res.json();
  return { email, me, org: me.memberships[0]?.organization.id as string | undefined };
}

export async function inviteInto(owner: BrowserContext, org: string, other: BrowserContext, email: string, role: string) {
  const inv = await apiCall(owner, 'POST', `/api/v1/organizations/${org}/invitations`, { email, role });
  await apiCall(other, 'POST', '/api/v1/invitations/accept', { token: inv.accept_path.split('token=')[1] });
}

export async function fleet(owner: BrowserContext, org: string, courierUserId?: string) {
  const O = `/api/v1/organizations/${org}`;
  const depot = await apiCall(owner, 'POST', `${O}/depots`, { name: `Hub ${uid()}`, line1: '1 Hub Road', city: 'New Delhi', country_code: 'IN', latitude: '28.613900', longitude: '77.209000' });
  const courier = await apiCall(owner, 'POST', `${O}/couriers`, { full_name: 'Ravi Courier', availability: 'available', ...(courierUserId ? { user_id: courierUserId } : {}) });
  const vehicle = await apiCall(owner, 'POST', `${O}/vehicles`, { registration_number: `DL ${uid().slice(0, 4).toUpperCase()}`, vehicle_type: 'van', capacity_value: '500', capacity_unit: 'kg' });
  const dispatch = await apiCall(owner, 'POST', `${O}/dispatches`, { courier_id: courier.id, vehicle_id: vehicle.id, planned_departure_at: new Date(Date.now() + 120_000).toISOString() });
  return { O, depot, courier, vehicle, dispatch };
}

export async function shipment(owner: BrowserContext, O: string, lat: number, lon: number, extra: Record<string, unknown> = {}) {
  return apiCall(owner, 'POST', `${O}/shipments`, {
    sender: located(28.6139, 77.209, { contact_name: 'Warehouse' }), recipient: located(lat, lon, { contact_name: 'Recipient' }),
    service_type: 'express', priority: 'normal', submit: true,
    parcels: [{ package_type: 'box', weight_kg: '2.5', length_cm: '30', width_cm: '20', height_cm: '10' }], ...extra });
}

