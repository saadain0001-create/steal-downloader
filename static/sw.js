// STEAL service worker: keeps the app shell available so the installed app opens instantly.
const SHELL = "steal-shell-v2";
const FILES = ["/", "/manifest.webmanifest", "/static/icons/icon-192.png", "/static/pixel/sky.png", "/static/pixel/wall.png",
  "/static/pixel/floor.png", "/static/pixel/cat.png", "/static/pixel/coin.png", "/static/pixel/heart.png",
  "/static/fonts/press-start-2p.woff2", "/static/fonts/vt323.woff2"];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return; // never cache downloads/API
  // Network first so updates show up; fall back to the cached shell when offline or asleep.
  e.respondWith(fetch(e.request).then((res) => {
    if (res.ok && (url.pathname === "/" || url.pathname.startsWith("/static/"))) {
      const copy = res.clone(); caches.open(SHELL).then((c) => c.put(url.pathname === "/" ? "/" : e.request, copy));
    }
    return res;
  }).catch(() => caches.match(url.pathname.startsWith("/?") || url.pathname === "/" ? "/" : e.request)));
});
