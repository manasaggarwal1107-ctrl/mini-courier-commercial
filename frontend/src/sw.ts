/// <reference lib="webworker" />
// Service worker (Phase 14): makes the app SHELL available offline so a courier can open
// the app and keep recording actions into the offline queue (src/offline/queue.ts).
// It never caches /api/ responses: business data, tokens and personal data are not stored
// by the service worker. Navigations are network-first with the cached shell as fallback;
// static assets are cache-first (chunk names are content-hashed).
const sw = self as unknown as ServiceWorkerGlobalScope;
const VERSION = 'mc-shell-v1';

sw.addEventListener('install', (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(['/', '/favicon.svg'])
    .catch(() => undefined)).then(() => sw.skipWaiting()));
});

sw.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
    .then(() => sw.clients.claim()));
});

sw.addEventListener('fetch', (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== sw.location.origin || url.pathname.startsWith('/api/')) return;
  if (req.mode === 'navigate') {
    event.respondWith(fetch(req).then((res) => {
      const copy = res.clone();
      void caches.open(VERSION).then((c) => c.put('/', copy));
      return res;
    }).catch(async () => (await caches.match('/')) ?? Response.error()));
    return;
  }
  if (url.pathname.startsWith('/assets/') || url.pathname === '/favicon.svg') {
    event.respondWith(caches.match(req)
      .then((hit) => hit ?? fetch(req).then((res) => {
        if (res.ok) { const copy = res.clone(); void caches.open(VERSION).then((c) => c.put(req, copy)); }
        return res;
      })));
  }
});
