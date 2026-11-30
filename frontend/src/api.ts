// Thin fetch wrapper. Every backend failure arrives as {"error": {code, message, details}}.
// Authentication uses HttpOnly cookies set by the server; this module only echoes the
// CSRF token (double-submit) and the selected organization. The server re-checks both.

export interface FieldError { field: string; message: string }

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details: unknown = null) {
    super(message);
  }
}

let currentOrg: string | null = null;
let onUnauthenticated: (() => void) | null = null;
let refreshing: Promise<boolean> | null = null;

/** Organization used for legacy planner endpoints (X-Organization-Id) and orgPath(). */
export function setCurrentOrganization(id: string | null) { currentOrg = id; }
export function getCurrentOrganization() { return currentOrg; }
export function setUnauthenticatedHandler(fn: (() => void) | null) { onUnauthenticated = fn; }

export function orgPath(path = ''): string {
  if (!currentOrg) throw new ApiError(0, 'no_organization', 'Select an organization first');
  return `/api/v1/organizations/${currentOrg}${path}`;
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const out = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== '') out.set(k, String(v));
  const s = out.toString();
  return s ? `?${s}` : '';
}

function csrfToken(): string | null {
  const match = document.cookie.split('; ').find((c) => c.startsWith('mc_csrf='));
  return match ? decodeURIComponent(match.slice('mc_csrf='.length)) : null;
}

const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

async function send(method: string, path: string, body?: unknown, extra?: Record<string, string>): Promise<Response> {
  const headers: Record<string, string> = { ...(extra ?? {}) };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (UNSAFE.has(method)) { const t = csrfToken(); if (t) headers['X-CSRF-Token'] = t; }
  if (currentOrg && path.startsWith('/api/') && !path.startsWith('/api/v1/auth') && !path.startsWith('/api/v1/organizations')) {
    headers['X-Organization-Id'] = currentOrg;
  }
  try {
    return await fetch(path, { method, headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, 'network', 'Cannot reach the server. Is the Mini-Courier backend still running?');
  }
}

/** Rotate the refresh token once, de-duplicating concurrent callers. */
export function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = send('POST', '/api/v1/auth/refresh', {}).then((r) => r.ok).catch(() => false)
      .finally(() => { window.setTimeout(() => { refreshing = null; }, 0); });
  }
  return refreshing;
}

async function request<T>(method: string, path: string, body?: unknown, extra?: Record<string, string>): Promise<T> {
  let res = await send(method, path, body, extra);
  const isAuthCall = path.startsWith('/api/v1/auth/');
  if (res.status === 401 && !isAuthCall) {
    if (await refreshSession()) res = await send(method, path, body, extra);
    if (res.status === 401) onUnauthenticated?.();
  }
  const text = await res.text();
  let data: unknown = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* non-JSON response */ }
  if (!res.ok) {
    const err = (data as { error?: { code: string; message: string; details?: unknown } } | null)?.error;
    throw new ApiError(res.status, err?.code ?? 'http_error', err?.message ?? `Request failed (${res.status})`, err?.details ?? null);
  }
  return data as T;
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  post: <T>(path: string, body: unknown = {}) => request<T>('POST', path, body),
  put: <T>(path: string, body: unknown) => request<T>('PUT', path, body),
  patch: <T>(path: string, body: unknown) => request<T>('PATCH', path, body),
  del: <T>(path: string, body?: unknown) => request<T>('DELETE', path, body),
  /** POST with an Idempotency-Key so a retried click or flaky network never applies an action twice. */
  postOnce: <T>(path: string, body: unknown, key: string = newKey()) => request<T>('POST', path, body, { 'Idempotency-Key': key }),
};

export function newKey(): string {
  const c = globalThis.crypto as Crypto | undefined;
  if (c?.randomUUID) return `ui-${c.randomUUID()}`;
  return `ui-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

/** Customer-portal path for an organization the signed-in user has a customer account with. */
export const portalPath = (orgId: string, path = '') => `/api/v1/portal/${orgId}${path}`;

/** Money in integer minor units -> display string, honouring zero/three-decimal currencies. */
const EXP: Record<string, number> = { JPY: 0, KRW: 0, VND: 0, CLP: 0, ISK: 0, BHD: 3, KWD: 3, OMR: 3, JOD: 3, TND: 3 };
export function money(minor: number | null | undefined, currency: string): string {
  if (minor === null || minor === undefined) return '-';
  const e = EXP[currency] ?? 2;
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency, minimumFractionDigits: e, maximumFractionDigits: e }).format(minor / 10 ** e); }
  catch { return `${currency} ${(minor / 10 ** e).toFixed(e)}`; }
}
/** Minor units -> major units as a number, for chart axes only (never for arithmetic on money). */
export const major = (minor: number, currency: string) => minor / 10 ** (EXP[currency] ?? 2);
/** User-typed decimal amount -> integer minor units (no floating-point arithmetic on money). */
export function parseMinor(value: string, currency: string): number | null {
  const e = EXP[currency] ?? 2;
  const m = value.trim().match(e ? new RegExp(`^([0-9]+)(?:[.]([0-9]{1,${e}}))?$`) : /^([0-9]+)$/);
  if (!m) return null;
  return Number(m[1]) * 10 ** e + Number((m[2] ?? '').padEnd(e, '0') || 0);
}

export const errorMessage = (e: unknown): string => (e instanceof Error ? e.message : 'Something went wrong');

/** What happened to an invitation email, as reported by the API (never claims "sent" for the dev outbox). */
export const inviteDeliveryMessage = (delivery: string): string => ({
  sent: 'Invitation emailed',
  dev_outbox: 'Invitation written to the local development outbox (not sent)',
  failed: 'The invitation was created but the email could not be sent; revoke it and invite again later',
  not_configured: 'Email is not configured: share the one-time link below',
} as Record<string, string>)[delivery] ?? 'Invitation created';

/** Field-level messages from a 422 response, keyed by field name. */
export function fieldErrors(e: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (e instanceof ApiError && Array.isArray(e.details)) {
    for (const d of e.details as FieldError[]) if (d?.field && !(d.field in out)) out[d.field] = d.message;
  }
  return out;
}

/** Downloads need the session cookie and organization header, so fetch then save a blob. */
export async function downloadFile(path: string, filename: string): Promise<void> {
  let res = await send('GET', path);
  if (res.status === 401 && await refreshSession()) res = await send('GET', path);
  if (!res.ok) {
    let message = `Download failed (${res.status})`;
    try { message = (await res.json()).error.message; } catch { /* keep default */ }
    throw new ApiError(res.status, 'download_failed', message);
  }
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
