// Service worker: makes the dashboard installable and readable offline.
// App shell: cache-first. Read-only data APIs: network-first, falling back to
// the last good copy (marked with an X-From-Cache header so the page can say
// it is showing old data). Ask, lens, filing and exposure always go to the
// network: they are on-demand and may cost money.
const VERSION = "gulf-risk-v2";  // bump when index.html changes (score pm-pctl-v1)
const SHELL = ["./", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];
const OFFLINE_APIS = ["api/summary", "api/upcoming", "api/brief"];

self.addEventListener("install", ev => {
  ev.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", ev => {
  ev.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== VERSION).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

async function networkFirst(req) {
  const cache = await caches.open(VERSION);
  try {
    const res = await fetch(req);
    if (res.ok) cache.put(req, res.clone());
    return res;
  } catch (e) {
    const hit = await cache.match(req, {ignoreSearch: false}) || await cache.match(req, {ignoreSearch: true});
    if (!hit) throw e;
    const headers = new Headers(hit.headers);
    headers.set("X-From-Cache", hit.headers.get("Date") || "1");
    return new Response(await hit.blob(), {status: 200, headers});
  }
}

self.addEventListener("fetch", ev => {
  const req = ev.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  const path = url.pathname.replace(/^\/+/, "");
  if (OFFLINE_APIS.some(p => path.endsWith(p))) { ev.respondWith(networkFirst(req)); return; }
  if (path.includes("api/")) return;  // on-demand APIs: straight to the network
  if (req.mode === "navigate") { ev.respondWith(networkFirst(new Request("./", {credentials: "same-origin"}))); return; }
  ev.respondWith(caches.match(req).then(hit => hit || fetch(req)));
});
