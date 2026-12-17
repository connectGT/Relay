const CACHE_NAME = "relay-shell-v9";
const CORE_ASSETS = [
  "/",
  "/manifest.json",
  "/static/styles.css?v=relay9",
  "/static/offline.js?v=relay9",
  "/static/app.js?v=relay9",
  "/static/icon-192.png",
  "/static/icon-512.png",
];
const OPTIONAL_ASSETS = [
  "https://cdn.jsdelivr.net/npm/gsap@3.12.5/dist/gsap.min.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async (cache) => {
      await Promise.allSettled(
        CORE_ASSETS.map(async (url) => {
          const resp = await fetch(url, { cache: "no-store" });
          if (resp.ok) await cache.put(url, resp);
        })
      );
      await Promise.allSettled(
        OPTIONAL_ASSETS.map(async (url) => {
          const resp = await fetch(url);
          if (resp.ok) await cache.put(url, resp);
        })
      );
      await self.skipWaiting();
    })
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.pathname.startsWith("/api/")) return;

  const isShellOrNav =
    req.mode === "navigate" ||
    url.pathname === "/" ||
    url.pathname === "/manifest.json" ||
    url.pathname.startsWith("/static/");

  if (!isShellOrNav && url.origin !== self.location.origin) {
    event.respondWith(
      fetch(req).catch(() => caches.match(req, { ignoreSearch: true }))
    );
    return;
  }

  if (!isShellOrNav) return;

  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp && resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
        }
        return resp;
      })
      .catch(async () => {
        const cached = await caches.match(req, { ignoreSearch: true });
        if (cached) return cached;
        if (req.mode === "navigate") {
          const shell = await caches.match("/", { ignoreSearch: true });
          if (shell) return shell;
        }
        return Response.error();
      })
  );
});
