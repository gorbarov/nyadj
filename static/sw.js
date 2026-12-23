const CACHE_NAME = 'nyadj-pwa-v1';
const ASSETS = ['/static/icon-192.png', '/static/icon-512.png', '/static/manifest.json'];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((c) => c.addAll(ASSETS)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (ASSETS.includes(url.pathname)) {
    event.respondWith(caches.match(event.request).then((r) => r || fetch(event.request)));
  }
});

self.addEventListener('notificationclick', (event) => {
  const n = event.notification;
  const act = event.action;
  const data = n.data || {};
  n.close();

  if (act && data.reqId && data.pin) {
    event.waitUntil((async () => {
      try {
        if (act === 'reject') {
          await fetch(`/api/admin/requests/${data.reqId}/reject`, {
            method: 'POST',
            headers: { 'X-Pin': data.pin },
          });
        } else if (act === 'approve_next' || act === 'approve_back') {
          await fetch(`/api/admin/requests/${data.reqId}/approve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Pin': data.pin },
            body: JSON.stringify({ position: act === 'approve_next' ? 'next' : 'back' }),
          });
        }
      } catch (e) {}
    })());
    return;
  }

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if (client.url.includes('/admin') && 'focus' in client) {
          client.postMessage({ type: 'open_requests' });
          return client.focus();
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow('/admin#requests');
      }
    })
  );
});
