/**
 * Namma Space: keeps the filming page on the phone, so that it opens without internet after one visit. Only this page and its
 * own files; pictures and the laptop are never touched. Newest version first, stored copy when there is no connection.
 */
const CACHE = 'namma-capture-v1';
const FILES = ['capture.html', ...['app', 'depth', 'draw', 'guide', 'livemap', 'names', 'send', 'store', 'work', 'xr'].map(n => `capture/${n}.js`), 'capture/style.css'];

self.addEventListener('install', e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener('activate', e => e.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith('namma-capture-') && k !== CACHE) await caches.delete(k);
  await self.clients.claim();
})()));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || !/\/capture(\.html$|\/)/.test(url.pathname)) return;
  e.respondWith((async () => {
    const cache = await caches.open(CACHE), key = url.origin + url.pathname;
    try {
      const r = await fetch(e.request, { signal: AbortSignal.timeout(4000) });
      if (r.ok) await cache.put(key, r.clone());
      return r;
    } catch (err) {
      const kept = await cache.match(key);
      if (kept) return kept;
      throw err;
    }
  })());
});
