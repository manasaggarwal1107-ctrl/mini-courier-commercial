# Mobile Strategy and Courier Offline Support (Phase 14)

## Decision: Progressive Web App (not a native app, for now)

| Need | PWA capability | Verdict |
|---|---|---|
| Assigned runs, stop order, delivery actions | Existing React screens, mobile layout | ✔ |
| Proof-of-delivery photo | `<input type="file" accept="image/*" capture="environment">` opens the camera on Android/iOS | ✔ |
| Location at a stop | Geolocation API, explicit opt-in per device, only when recording an action | ✔ |
| Unreliable connectivity | Service worker caches the app shell; actions queue locally with idempotency keys | ✔ (foreground) |
| Background sync / continuous tracking | Limited on iOS; deliberately not wanted (privacy) | ✘ by design |
| Push notifications | Possible on Android and iOS 16.4+ PWA; not implemented | later |
| Maintenance | One codebase, one API, same authorisation model | ✔ |

A native (React Native) app is justified only if the business later needs background location, barcode scanning at high volume, MDM-managed devices or store distribution. The API is already suitable for it (idempotent courier actions, batch sync endpoint, API-key-free cookie auth or future OAuth).

## Offline queue (implemented and tested)

`frontend/src/offline/queue.ts` + the courier run screen:
- Every action gets its **idempotency key and device timestamp when recorded**; retries reuse them.
- While offline (or while older actions are still queued, to preserve order) actions go to a per-user/per-organization queue in `localStorage`; photos taken offline are stored (bounded to ~2.4 MB total) and uploaded first with their own idempotency key.
- On reconnect (and every 15 s while items wait, subject to the backoff below) the queue uploads through `POST /courier/dispatches/{id}/sync`, which replays in real-world order and answers applied / duplicate / rejected per item.
- Applied and duplicate items leave the queue. Errors are classified (`classifyError` in `queue.ts`):
  - **401** (after the API client's silent session refresh failed): the queue is **paused**, nothing is dropped or turned into a conflict, the courier sees "Sign in again to upload saved updates", and uploading resumes when the same user signs in again;
  - **offline / 408 / 5xx**: kept, retried with bounded exponential backoff (5 s doubling to 5 min); **429**: kept, retried after 60 s;
  - an attempt still running server-side (`idempotency_in_progress`): kept and retried after backoff;
  - **403/404** (run reassigned) or a refused batch (other 4xx), and per-item business rejections: shown as conflicts with **Retry** (same idempotency key) and Dismiss.
- **Lost responses.** If a request reached the server and was applied but the phone never received the answer, the same logical operation is queued with its ORIGINAL idempotency key and device time; the server fingerprints the validated action without transport-only fields (`device_sent_at`, the key itself), identically for `/actions` and `/sync`, so the retry is answered `duplicate` and applied exactly once. (Before the remediation the fingerprint included `device_sent_at`, so such a retry was refused as a reused key, and a mid-flight failure re-queued the action under a new key without its captured location.)
- The UI shows "waiting to sync" per stop, blocks duplicate taps, and shows a connection banner with the pending count.
- Limits: the app must be open to sync (no background sync); queue capped at 100 actions; `localStorage` is per browser profile — clearing site data loses unsynced actions. The queue is keyed by user and organization, so another person signing in on the same device never sees or uploads it; it stays stored on the device until its owner signs in again (it is not deleted on sign-out, so no delivery update is silently discarded).

Tests: 16 unit tests (`queue.test.ts` ordering, key stability, duplicates, rejections, photos, bounds; `queue-recovery.test.ts` error classes, 401 pause/resume with the original key and device time, backoff and 429, mid-flight re-queue answered `duplicate`, in-progress deferral, retryable conflicts, per-user isolation); backend `test_offline_sync_recovery.py` (lost response then sync = duplicate, repeated syncs with new `device_sent_at` apply once, key reuse for a different action refused, revoked session → 401 with nothing applied → sign-in → applied once, another courier cannot replay); browser scenarios "Courier offline" (offline → record → reload → reconnect → exactly one event) and "Courier offline + expired session" (revoked session → sign-in prompt, action still queued and not a conflict → sign-in → applied exactly once), on desktop Chromium/Firefox/WebKit and Pixel 7 / iPhone 14 profiles.

## Location privacy

Off by default. When enabled on a device, the position is read once per recorded action and stored with that event as delivery evidence; no background, periodic or continuous tracking exists. Retention of coordinates is an open owner/legal decision.

## Customer mobile experience

The customer portal and public tracking pages use the same responsive shell and pass the axe scans; mobile-width layout is checked for horizontal overflow in the browser suite. Portal invoices, shipment requests and account settings are available on phones.

## Service worker

`src/sw.ts` (registered on secure origins only): network-first navigation with cached shell fallback, cache-first for content-hashed assets; **never caches `/api/` responses** (no business data or tokens in caches). Not registered under automation (`navigator.webdriver`), so its offline-shell behaviour is verified manually only.
