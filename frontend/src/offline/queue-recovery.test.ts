// Remediation D: authentication recovery, error classification, backoff and key preservation.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  BACKOFF_BASE_MS, OfflineQueue, RATE_LIMIT_BACKOFF_MS, classifyError, emptyState, localStorageQueue,
  type QueueState, type QueueStorage, type SyncTransport,
} from './queue';

function memory(): QueueStorage {
  let state = emptyState();
  return { load: () => structuredClone(state), save: (s: QueueState) => { state = structuredClone(s); } };
}

type Mode = { status: number } | 'ok' | ((actions: Record<string, unknown>[]) => unknown);

function scripted(modes: Mode[], calls: Record<string, unknown>[][] = []): SyncTransport {
  return {
    uploadPhoto: async (p) => `obj-${p.uploadKey}`,
    sync: async (_d, actions) => {
      calls.push(structuredClone(actions));
      const mode = modes.length > 1 ? modes.shift()! : modes[0];
      if (mode === 'ok') return { results: actions.map((a) => ({ idempotency_key: a.idempotency_key as string, result: 'applied' })) } as never;
      if (typeof mode === 'function') return mode(actions) as never;
      throw Object.assign(new Error(`HTTP ${mode.status}`), { status: mode.status });
    },
  };
}

function clock(start = '2026-11-29T10:00:00Z') {
  let t = Date.parse(start);
  return { now: () => new Date(t), advance: (ms: number) => { t += ms; } };
}

test('error classes: 401 auth, 408/0/5xx transient, 429 rate limited, 403/404 stale, other 4xx invalid', () => {
  const c = (status: number) => classifyError({ status });
  assert.equal(c(401), 'auth');
  for (const s of [0, 408, 500, 502, 503]) assert.equal(c(s), 'transient');
  assert.equal(c(429), 'rate_limited');
  assert.equal(c(403), 'stale_assignment');
  assert.equal(c(404), 'stale_assignment');
  for (const s of [400, 409, 422]) assert.equal(c(s), 'invalid');
});

test('session expiry: 401 keeps the action queued (no conflict), pauses, and resumes with the same key', async () => {
  const calls: Record<string, unknown>[][] = [];
  const q = new OfflineQueue(memory(), scripted([{ status: 401 }, 'ok'], calls));
  const a = q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: { proof: { recipient_name: 'R' } } });
  const first = await q.flush('d1');
  assert.equal(first.authRequired, true);
  assert.equal(q.state().pending.length, 1);
  assert.equal(q.state().conflicts.length, 0);
  assert.equal((await q.flush('d1')).deferred, true);              // paused: no retries with expired credentials
  assert.equal(calls.length, 1);
  q.resumeAfterSignIn();                                            // same user signed in again
  assert.equal((await q.flush('d1')).applied, 1);
  assert.equal(q.state().pending.length, 0);
  assert.equal(calls[1][0].idempotency_key, a.key);                 // original key preserved
  assert.equal(calls[1][0].occurred_at, a.occurredAt);              // original device time preserved
});

test('transient failures back off exponentially (bounded) and 429 waits longer', async () => {
  const clk = clock();
  const q = new OfflineQueue(memory(), scripted([{ status: 503 }, { status: 503 }, { status: 429 }, 'ok']), clk.now);
  q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  assert.equal((await q.flush('d1')).networkError, true);
  assert.equal(Date.parse(q.state().retryAt!) - clk.now().getTime(), BACKOFF_BASE_MS);
  clk.advance(BACKOFF_BASE_MS);
  await q.flush('d1');
  assert.equal(Date.parse(q.state().retryAt!) - clk.now().getTime(), 2 * BACKOFF_BASE_MS);
  clk.advance(2 * BACKOFF_BASE_MS);
  await q.flush('d1');
  assert.equal(Date.parse(q.state().retryAt!) - clk.now().getTime(), RATE_LIMIT_BACKOFF_MS);
  assert.equal((await q.flush('d1')).deferred, true);
  clk.advance(RATE_LIMIT_BACKOFF_MS);
  assert.equal((await q.flush('d1')).applied, 1);
  assert.equal(q.state().failures, 0);
  assert.equal(q.state().pending.length, 0);
});

test('a request that failed mid-flight is re-queued with its ORIGINAL key; a server "duplicate" completes it', async () => {
  const calls: Record<string, unknown>[][] = [];
  const q = new OfflineQueue(memory(), scripted([(actions) => ({ results: [
    { idempotency_key: actions[0].idempotency_key, result: 'duplicate', status: 200 }] })], calls));
  const original = { key: 'ui-original-key-123', occurredAt: '2026-11-29T09:59:00.000Z' };
  q.enqueue({ dispatchId: 'd1', action: 'pickup', stopId: 's1', payload: { latitude: '28.700100' }, ...original });
  q.enqueue({ dispatchId: 'd1', action: 'pickup', stopId: 's1', payload: {}, ...original });     // same op twice: no-op
  assert.equal(q.state().pending.length, 1);
  const r = await q.flush('d1');
  assert.equal(r.duplicates, 1);
  assert.equal(calls[0][0].idempotency_key, original.key);
  assert.equal(calls[0][0].occurred_at, original.occurredAt);
  assert.equal(calls[0][0].latitude, '28.700100');                 // captured evidence travels with the retry
  assert.equal(q.state().pending.length, 0);
});

test('an attempt still in progress on the server is deferred, not turned into a conflict', async () => {
  const clk = clock();
  const q = new OfflineQueue(memory(), scripted([(actions) => ({ results: [{ idempotency_key: actions[0].idempotency_key,
    result: 'rejected', status: 409, error: { code: 'idempotency_in_progress', message: 'busy' } }] }), 'ok']), clk.now);
  q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  await q.flush('d1');
  assert.equal(q.state().pending.length, 1);
  assert.equal(q.state().conflicts.length, 0);
  clk.advance(BACKOFF_BASE_MS);
  assert.equal((await q.flush('d1')).applied, 1);
});

test('genuine business rejections stay visible and can be retried with the same key', async () => {
  const calls: Record<string, unknown>[][] = [];
  const q = new OfflineQueue(memory(), scripted([(actions) => ({ results: [{ idempotency_key: actions[0].idempotency_key,
    result: 'rejected', status: 409, error: { code: 'invalid_stop_state', message: 'Stop already completed' } }] }), 'ok'], calls));
  const a = q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: {} });
  await q.flush('d1');
  assert.equal(q.state().conflicts[0].code, 'invalid_stop_state');
  assert.equal(q.state().conflicts[0].status, 409);
  q.retryConflict(a.key);
  assert.equal(q.state().conflicts.length, 0);
  await q.flush('d1');
  assert.equal(calls[1][0].idempotency_key, a.key);
});

test('a refused batch (422) and a reassigned run (404) become actionable conflicts, never silent loss', async () => {
  for (const status of [422, 404]) {
    const q = new OfflineQueue(memory(), scripted([{ status }]));
    q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
    await q.flush('d1');
    const s = q.state();
    assert.equal(s.pending.length, 0);
    assert.equal(s.conflicts.length, 1);
    assert.equal(s.conflicts[0].code, status === 404 ? 'dispatch_unavailable' : 'batch_rejected');
    q.retryConflict(s.conflicts[0].item.key);
    assert.equal(q.state().pending.length, 1);
  }
});

test("one user's queue is invisible to another user on the same device", () => {
  const store = new Map<string, string>();
  (globalThis as { localStorage?: Storage }).localStorage = {
    getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v); },
    removeItem: (k: string) => { store.delete(k); }, clear: () => store.clear(), key: () => null, length: 0,
  } as Storage;
  const transport = scripted(['ok']);
  const alice = new OfflineQueue(localStorageQueue('user-alice:org-1'), transport);
  alice.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: {} });
  const bob = new OfflineQueue(localStorageQueue('user-bob:org-1'), transport);
  assert.equal(bob.state().pending.length, 0);
  assert.equal(bob.pendingFor('d1').length, 0);
  assert.equal(new OfflineQueue(localStorageQueue('user-alice:org-1'), transport).state().pending.length, 1);
  delete (globalThis as { localStorage?: Storage }).localStorage;
});
