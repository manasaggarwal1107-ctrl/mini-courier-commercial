import assert from 'node:assert/strict';
import { test } from 'node:test';
import { OfflineQueue, emptyState, type QueueState, type QueueStorage, type SyncTransport } from './queue';

function memory(): QueueStorage & { state: QueueState } {
  const box = { state: emptyState() };
  return Object.assign(box, { load: () => structuredClone(box.state), save: (s: QueueState) => { box.state = structuredClone(s); } });
}

function transport(results: (body: Record<string, unknown>[]) => unknown, calls: Record<string, unknown>[][] = []): SyncTransport & { uploads: string[] } {
  const uploads: string[] = [];
  return {
    uploads,
    uploadPhoto: async (photo) => { uploads.push(photo.uploadKey); return `obj-${photo.uploadKey}`; },
    sync: async (_id, actions) => { calls.push(actions); return results(actions) as never; },
  };
}

const ok = (actions: Record<string, unknown>[]) => ({ results: actions.map((a) => ({ idempotency_key: a.idempotency_key as string, result: 'applied' })) });

test('keys and device time are fixed when the action is recorded', () => {
  const q = new OfflineQueue(memory(), transport(ok), () => new Date('2026-11-29T10:00:00Z'));
  const a = q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  assert.match(a.key, /^offline-/);
  assert.equal(a.occurredAt, '2026-11-29T10:00:00.000Z');
  assert.equal(q.pendingFor('d1').length, 1);
});

test('duplicate taps for the same stop and action are refused locally', () => {
  const q = new OfflineQueue(memory(), transport(ok));
  q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: {} });
  assert.throws(() => q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: {} }), /already waiting/);
});

test('flush uploads in recording order with stable idempotency keys, then clears', async () => {
  const calls: Record<string, unknown>[][] = [];
  const q = new OfflineQueue(memory(), transport(ok, calls));
  const first = q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  const second = q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1x', payload: { proof: { recipient_name: 'A' } } });
  const r = await q.flush('d1');
  assert.equal(r.applied, 2);
  assert.deepEqual(calls[0].map((c) => c.idempotency_key), [first.key, second.key]);
  assert.equal(q.state().pending.length, 0);
});

test('network failure keeps everything for retry; the retry reuses the same keys', async () => {
  let fail = true;
  const calls: Record<string, unknown>[][] = [];
  const t: SyncTransport = { uploadPhoto: async () => 'x', sync: async (_d, actions) => {
    calls.push(actions);
    if (fail) throw Object.assign(new Error('offline'), { status: 0 });
    return ok(actions) as never;
  } };
  let clock = Date.parse('2026-11-29T10:00:00Z');
  const q = new OfflineQueue(memory(), t, () => new Date(clock));
  const a = q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  assert.equal((await q.flush('d1')).networkError, true);
  assert.equal(q.state().pending.length, 1);
  fail = false;
  assert.equal((await q.flush('d1')).deferred, true);           // inside the backoff window: not retried yet
  clock += 5_000;
  assert.equal((await q.flush('d1')).applied, 1);
  assert.equal(calls[0][0].idempotency_key, a.key);
  assert.equal(calls[1][0].idempotency_key, a.key);
});

test('server duplicates are treated as done; rejections become visible conflicts', async () => {
  const q = new OfflineQueue(memory(), transport((actions) => ({ results: [
    { idempotency_key: actions[0].idempotency_key, result: 'duplicate' },
    { idempotency_key: actions[1].idempotency_key, result: 'rejected', error: { code: 'stop_not_open', message: 'Stop already completed' } },
  ] })));
  q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's2', payload: {} });
  const r = await q.flush('d1');
  assert.equal(r.duplicates, 1);
  assert.equal(r.rejected, 1);
  const s = q.state();
  assert.equal(s.pending.length, 0);
  assert.equal(s.conflicts[0].code, 'stop_not_open');
});

test('a run that is no longer assigned turns the whole batch into conflicts (stale assignment)', async () => {
  const t: SyncTransport = { uploadPhoto: async () => 'x', sync: async () => { throw Object.assign(new Error('nf'), { status: 404 }); } };
  const q = new OfflineQueue(memory(), t);
  q.enqueue({ dispatchId: 'd1', action: 'arrive', stopId: 's1', payload: {} });
  const r = await q.flush('d1');
  assert.equal(r.rejected, 1);
  assert.equal(q.state().conflicts[0].code, 'dispatch_unavailable');
});

test('offline photos are uploaded first with their own idempotency key and linked to the proof', async () => {
  const calls: Record<string, unknown>[][] = [];
  const t = transport(ok, calls);
  const q = new OfflineQueue(memory(), t);
  q.enqueue({ dispatchId: 'd1', action: 'deliver', stopId: 's1', payload: { proof: { recipient_name: 'B' } },
    photo: { contentType: 'image/png', dataBase64: 'AAAA', uploadKey: 'up-1' } });
  await q.flush('d1');
  assert.deepEqual(t.uploads, ['up-1']);
  assert.deepEqual(calls[0][0].proof, { recipient_name: 'B', photo_object_id: 'obj-up-1' });
});

test('queue size and photo storage are bounded', () => {
  const q = new OfflineQueue(memory(), transport(ok));
  assert.throws(() => q.enqueue({ dispatchId: 'd', action: 'deliver', stopId: 'p', payload: {},
    photo: { contentType: 'image/png', dataBase64: 'A'.repeat(2_500_000), uploadKey: 'k' } }), /room/);
  for (let i = 0; i < 100; i++) q.enqueue({ dispatchId: 'd', action: 'arrive', stopId: `s${i}`, payload: {} });
  assert.throws(() => q.enqueue({ dispatchId: 'd', action: 'arrive', stopId: 'x', payload: {} }), /Too many/);
});

