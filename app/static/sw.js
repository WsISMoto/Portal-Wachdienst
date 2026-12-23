// Service Worker: macht die Web-App installierbar. Bewusst kein Offline-Cache der Daten –
// gestempelt wird immer direkt beim Server, damit keine Buchung verloren geht.
// Die App-Dateien kommen immer frisch vom Server („network first“), so sind Updates sofort da.
const CACHE = "portal-wachdienst-v1";
const DATEIEN = ["/static/style.css", "/static/common.js", "/static/icon.svg"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(DATEIEN))); self.skipWaiting(); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(k => Promise.all(k.filter(x => x !== CACHE).map(x => caches.delete(x)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || !url.pathname.startsWith("/static/")) return;
  e.respondWith(fetch(e.request).then(r => { const k = r.clone(); caches.open(CACHE).then(c => c.put(e.request, k)); return r; })
    .catch(() => caches.match(e.request)));
});
