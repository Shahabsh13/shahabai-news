// Shahab News service worker: shell stale-while-revalidate, data network-first with offline copy, news images from the offline image cache.
const CACHE = 'shahab-news-v103';
const DATA = 'shahab-data';   // persistent: data/*.json + live prices
const IMG = 'shahab-img';     // persistent: news images saved by the download button (page manages it)
const KEEP = [CACHE, DATA, IMG];
const SHELL = ['./', './index.html', './manifest.webmanifest', './icon-192.png', './icon-512.png', './icon-maskable-512.png', './apple-touch-icon.png', './favicon.svg', './favicon-32.png', './badge-96.png', './hark.css', './hark.js', './hero-mist.jpg'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => Promise.all(SHELL.map(u => c.add(new Request(u, { cache: 'reload' })).catch(() => {})))));
  self.skipWaiting();
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => !KEEP.includes(k)).map(k => caches.delete(k)))));
  self.clients.claim();
});
const strip = u => { const x = new URL(u); x.search = ''; return x.href; };
function timeout(p, ms) { return new Promise((res, rej) => { const t = setTimeout(() => rej(new Error('timeout')), ms); p.then(v => { clearTimeout(t); res(v); }, e => { clearTimeout(t); rej(e); }); }); }
function networkFirst(req, cacheName, key, ms) {
  return timeout(fetch(req), ms).then(res => {
    if (res && res.ok) { const copy = res.clone(); caches.open(cacheName).then(c => c.put(key, copy)); }
    return res;
  }).catch(() => caches.open(cacheName).then(c => c.match(key)).then(r => r || Response.error()));
}
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin === location.origin) {
    if (url.pathname.includes('/data/') && url.pathname.endsWith('.json')) { e.respondWith(networkFirst(req, DATA, strip(req.url), 8000)); return; }
    if (req.mode === 'navigate' || SHELL.some(s => url.pathname.endsWith(s.replace('./', '/')) && s !== './')) {
      // stale-while-revalidate: open instantly from cache, refresh copy in background
      const key = req.mode === 'navigate' ? './index.html' : req;
      e.respondWith(caches.open(CACHE).then(c => c.match(key).then(hit => {
        const net = fetch(req.mode === 'navigate' ? new Request(req.url, { cache: 'no-cache', credentials: 'same-origin' }) : new Request(req, { cache: 'no-cache' })).then(res => { if (res && res.ok) c.put(key, res.clone()); return res; });
        if (hit) { e.waitUntil(net.catch(() => {})); return hit; }
        return net.catch(() => c.match('./index.html'));
      })));
      return;
    }
    e.respondWith(caches.open(CACHE).then(c => c.match(req).then(hit => hit || fetch(req).then(res => { if (res && res.ok) c.put(req, res.clone()); return res; }))));
    return;
  }
  if (url.hostname.endsWith('workers.dev') && url.pathname === '/prices') { e.respondWith(networkFirst(req, DATA, 'https://shahab.local/prices-live', 6000)); return; }
  if (req.destination === 'image') {
    e.respondWith(caches.open(IMG).then(c => c.match(req.url)).then(hit => hit || fetch(req)));
  }
});
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : '' }; }
  e.waitUntil(self.registration.showNotification(d.title || 'دستیار خبری', {
    body: d.body || '', tag: d.tag || undefined, dir: 'rtl', lang: 'fa',
    icon: './icon-192.png', badge: './badge-96.png', data: { url: d.url || './' }
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || './';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(cs => {
    for (const c of cs) { if (c.url.startsWith(self.registration.scope) && 'focus' in c) { c.navigate(url); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
