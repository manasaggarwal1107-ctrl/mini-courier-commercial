// Courier offline action queue (Phase 14).
//
// Guarantees (tested in src/offline/queue.test.ts and the e2e offline scenario):
// * every action gets its idempotency key and device timestamp WHEN IT IS RECORDED, so a
//   retry - after a timeout, a reload or days offline - can never create a second event;
// * actions are uploaded in recording order through POST /courier/dispatches/{id}/sync,
//   which replays them server-side in real-world order and reports applied / duplicate /
//   rejected per item;
// * applied and duplicate items leave the queue; business rejections (e.g. the stop was
//   reassigned or already resolved by the dispatcher) become conflicts the courier can RETRY
//   (same key) or dismiss - they are never retried blindly;
// * a network failure, 408, 429 or 5xx leaves the queue untouched and backs off (bounded);
// * a 401 that survives the silent session refresh PAUSES the queue (authRequired) - nothing
//   is dropped or turned into a conflict; it resumes when the same user signs in again;
// * a request that failed mid-flight is re-queued with its ORIGINAL key and device time, and
//   the server fingerprints the logical action (not transport fields), so if the first attempt
//   was in fact applied, the retry comes back as "duplicate" and is not applied twice;
// * proof photos taken offline are kept (bounded) and uploaded idempotently first.
//
// This is NOT background sync: the app must be open for queued actions to upload.

export interface QueuedAction {
  key: string;                       // idempotency key (also the local id)
  dispatchId: string;
  action: string;
  stopId?: string;
  occurredAt: string;                // device time at recording
  payload: Record<string, unknown>;  // reason_code, notes, proof, coordinates ...
  photo?: { contentType: string; dataBase64: string; uploadKey: string };
}

export interface Conflict { item: QueuedAction; code: string; message: string; at: string; status?: number }

/** ``authRequired``: the server answered 401 even after the silent session refresh. Nothing is
 *  dropped; uploading pauses until the SAME user signs in again. ``retryAt``/``failures``:
 *  bounded exponential backoff after transient failures (offline, 408, 429, 5xx). */
export interface QueueState {
  pending: QueuedAction[]; conflicts: Conflict[];
  authRequired?: boolean; retryAt?: string | null; failures?: number;
}

export interface QueueStorage { load(): QueueState; save(state: QueueState): void }

export interface SyncTransport {
  uploadPhoto(photo: NonNullable<QueuedAction['photo']>): Promise<string>;           // -> object id
  sync(dispatchId: string, actions: Record<string, unknown>[]): Promise<{
    results: { idempotency_key: string; result: 'applied' | 'duplicate' | 'rejected'; status?: number; error?: { code: string; message: string } }[];
    dispatch?: unknown;
  }>;
}

export const MAX_QUEUE = 100;                 // matches the server batch limit
export const MAX_PHOTO_BYTES_TOTAL = 2_400_000;
export const BACKOFF_BASE_MS = 5_000;
export const BACKOFF_MAX_MS = 5 * 60_000;
export const RATE_LIMIT_BACKOFF_MS = 60_000;

export function emptyState(): QueueState { return { pending: [], conflicts: [], authRequired: false, retryAt: null, failures: 0 }; }

/** One queue per (user, organization) - another person signing in on the same device never sees it. */
export function localStorageQueue(name: string): QueueStorage {
  const key = `mc-offline-queue:${name}`;
  return {
    load() {
      try { const raw = localStorage.getItem(key); return raw ? { ...emptyState(), ...JSON.parse(raw) as QueueState } : emptyState(); }
      catch { return emptyState(); }
    },
    save(state) { localStorage.setItem(key, JSON.stringify(state)); },
  };
}

export type ErrorClass = 'auth' | 'transient' | 'rate_limited' | 'stale_assignment' | 'invalid';

/** How an HTTP failure of the WHOLE sync request is handled (per-item results are separate). */
export function classifyError(e: unknown): ErrorClass {
  const status = (e as { status?: number } | null)?.status ?? 0;
  if (status === 401) return 'auth';
  if (status === 429) return 'rate_limited';
  if (status === 0 || status === 408 || status >= 500) return 'transient';
  if (status === 403 || status === 404) return 'stale_assignment';
  return 'invalid';                                  // other 4xx: the batch itself was refused
}

export class OfflineQueue {
  private listeners = new Set<(s: QueueState) => void>();
  private flushing: Promise<FlushResult> | null = null;

  constructor(private storage: QueueStorage, private transport: SyncTransport,
              private now: () => Date = () => new Date()) {}

  state(): QueueState { return this.storage.load(); }

  subscribe(fn: (s: QueueState) => void): () => void { this.listeners.add(fn); return () => this.listeners.delete(fn); }

  private commit(state: QueueState) { this.storage.save(state); for (const l of this.listeners) l(state); }

  /** Record an action locally. Returns the queued item (with its idempotency key).
   *  Pass ``key``/``occurredAt`` of a request that failed mid-flight so its retry is the SAME logical operation. */
  enqueue(item: Omit<QueuedAction, 'key' | 'occurredAt'> & { key?: string; occurredAt?: string }): QueuedAction {
    const state = this.state();
    if (state.pending.length >= MAX_QUEUE) throw new Error('Too many unsynchronised actions on this device; reconnect to upload them first.');
    const photoBytes = state.pending.reduce((n, a) => n + (a.photo?.dataBase64.length ?? 0), 0) + (item.photo?.dataBase64.length ?? 0);
    if (photoBytes > MAX_PHOTO_BYTES_TOTAL) throw new Error('Not enough room to keep another photo offline; reconnect first.');
    if (item.key && state.pending.some((a) => a.key === item.key)) return state.pending.find((a) => a.key === item.key)!;
    if (item.stopId && state.pending.some((a) => a.stopId === item.stopId && a.action === item.action)) {
      throw new Error('This action is already waiting to sync for this stop.');
    }
    const queued: QueuedAction = { ...item, key: item.key ?? newQueueKey(), occurredAt: item.occurredAt ?? this.now().toISOString() };
    this.commit({ ...state, pending: [...state.pending, queued] });
    return queued;
  }

  pendingFor(dispatchId: string): QueuedAction[] { return this.state().pending.filter((a) => a.dispatchId === dispatchId); }

  /** A sync may run now (not paused for sign-in and not inside a backoff window). */
  canSync(): boolean {
    const s = this.state();
    return !s.authRequired && (!s.retryAt || new Date(s.retryAt).getTime() <= this.now().getTime());
  }

  /** Called after the same user signed in again: lift the pause and the backoff. */
  resumeAfterSignIn() {
    const s = this.state();
    this.commit({ ...s, authRequired: false, retryAt: null, failures: 0 });
  }

  dismissConflict(key: string) {
    const s = this.state();
    this.commit({ ...s, conflicts: s.conflicts.filter((c) => c.item.key !== key) });
  }

  /** Put a conflict back in the queue with its ORIGINAL key (e.g. after the dispatcher fixed the run). */
  retryConflict(key: string) {
    const s = this.state();
    const c = s.conflicts.find((x) => x.item.key === key);
    if (!c) return;
    this.commit({ ...s, conflicts: s.conflicts.filter((x) => x.item.key !== key), pending: [...s.pending, c.item], retryAt: null });
  }

  /** Upload everything queued for ``dispatchId``. Concurrent calls share one flush. */
  flush(dispatchId: string, opts: { force?: boolean } = {}): Promise<FlushResult> {
    if (!opts.force && !this.canSync()) {
      const s = this.state();
      return Promise.resolve({ ...EMPTY_RESULT, authRequired: !!s.authRequired, deferred: true });
    }
    if (!this.flushing) this.flushing = this.doFlush(dispatchId).finally(() => { this.flushing = null; });
    return this.flushing;
  }

  private backoff(state: QueueState, ms?: number): QueueState {
    const failures = (state.failures ?? 0) + 1;
    const delay = ms ?? Math.min(BACKOFF_MAX_MS, BACKOFF_BASE_MS * 2 ** (failures - 1));
    return { ...state, failures, retryAt: new Date(this.now().getTime() + delay).toISOString() };
  }

  private async doFlush(dispatchId: string): Promise<FlushResult> {
    const items = this.pendingFor(dispatchId);
    if (items.length === 0) return { ...EMPTY_RESULT };
    const body: Record<string, unknown>[] = [];
    try {
      for (const item of items) {
        const payload = { ...item.payload };
        if (item.photo) {
          const objectId = await this.transport.uploadPhoto(item.photo);     // idempotent via uploadKey
          payload.proof = { ...(payload.proof as Record<string, unknown> ?? {}), photo_object_id: objectId };
        }
        body.push({ ...payload, action: item.action, stop_id: item.stopId, idempotency_key: item.key,
                    occurred_at: item.occurredAt, device_sent_at: this.now().toISOString() });
      }
      const res = await this.transport.sync(dispatchId, body);
      const byKey = new Map(res.results.map((r) => [r.idempotency_key, r]));
      const state = this.state();
      const done = new Set<string>();
      const conflicts = [...state.conflicts];
      let applied = 0, duplicates = 0, rejected = 0, deferredItems = 0;
      for (const item of items) {
        const r = byKey.get(item.key);
        if (!r) continue;                                   // not acknowledged: keep for the next flush
        if (r.result === 'rejected' && r.status !== undefined && (r.status === 409 && r.error?.code === 'idempotency_in_progress')) {
          deferredItems++;                                  // the original attempt is still running server-side
          continue;
        }
        done.add(item.key);
        if (r.result === 'applied') applied++;
        else if (r.result === 'duplicate') duplicates++;
        else {
          rejected++;
          conflicts.push({ item, code: r.error?.code ?? 'rejected', message: r.error?.message ?? 'Rejected by the server',
                           at: this.now().toISOString(), status: r.status });
        }
      }
      const next: QueueState = { ...state, pending: state.pending.filter((a) => !done.has(a.key)), conflicts,
                                 authRequired: false, retryAt: null, failures: 0 };
      this.commit(deferredItems ? this.backoff(next) : next);
      return { ...EMPTY_RESULT, applied, duplicates, rejected, dispatch: res.dispatch };
    } catch (e) {
      const kind = classifyError(e);
      const state = this.state();
      if (kind === 'auth') {                               // keep everything; wait for sign-in
        this.commit({ ...state, authRequired: true });
        return { ...EMPTY_RESULT, authRequired: true };
      }
      if (kind === 'transient' || kind === 'rate_limited') {
        this.commit(this.backoff(state, kind === 'rate_limited' ? RATE_LIMIT_BACKOFF_MS : undefined));
        return { ...EMPTY_RESULT, networkError: true };
      }
      // stale assignment (403/404) or a refused batch: keep every item as an actionable conflict
      const keys = new Set(items.map((i) => i.key));
      const status = (e as { status?: number } | null)?.status;
      const message = kind === 'stale_assignment'
        ? 'This run is no longer assigned to you. Contact your dispatcher, then retry or dismiss.'
        : ((e as Error | null)?.message || 'The server refused this batch.');
      this.commit({ ...state, pending: state.pending.filter((a) => !keys.has(a.key)),
        conflicts: [...state.conflicts, ...items.map((item) => ({ item, code: kind === 'stale_assignment' ? 'dispatch_unavailable' : 'batch_rejected',
          message, at: this.now().toISOString(), status }))] });
      return { ...EMPTY_RESULT, rejected: items.length };
    }
  }
}

export interface FlushResult {
  applied: number; duplicates: number; rejected: number; networkError: boolean;
  authRequired?: boolean; deferred?: boolean; dispatch?: unknown;
}
const EMPTY_RESULT: FlushResult = { applied: 0, duplicates: 0, rejected: 0, networkError: false };

export function newQueueKey(): string {
  const c = globalThis.crypto as Crypto | undefined;
  return c?.randomUUID ? `offline-${c.randomUUID()}` : `offline-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

