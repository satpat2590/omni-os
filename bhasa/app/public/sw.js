// Bhasa Studio service worker: caches the static app shell for offline launch
// without caching authenticated /api/* bridge responses.
const CACHE_PREFIX = "bhasa-shell-";
const CACHE_NAME = `${CACHE_PREFIX}v1`;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async (cache) => {
      await cache.addAll(["./", "./index.html", "./manifest.webmanifest", "./icon.svg"]);
      // Cache the built entry point before the first controlled navigation.
      const page = await cache.match("./index.html");
      const html = await page.text();
      const assets = Array.from(html.matchAll(/(?:src|href)="(\.\/assets\/[^"]+)"/g), (match) => match[1]);
      await cache.addAll(assets);
    }),
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((k) => k.startsWith(CACHE_PREFIX) && k !== CACHE_NAME).map((k) => caches.delete(k)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (!url.href.startsWith(self.registration.scope)) return;
  const relative = url.pathname.slice(new URL(self.registration.scope).pathname.length);
  if (
    !relative.startsWith("assets/") &&
    !["", "index.html", "manifest.webmanifest", "icon.svg"].includes(relative)
  )
    return;

  event.respondWith(
    fetch(req)
      .then((res) => {
        if (res.ok && res.type === "basic") {
          const copy = res.clone();
          caches
            .open(CACHE_NAME)
            .then((cache) => cache.put(req, copy))
            .catch(() => undefined);
        }
        return res;
      })
      .catch(async () => {
        const cache = await caches.open(CACHE_NAME);
        // Preloaded hashed assets can have different request headers from a module fetch.
        const hit = await cache.match(req, { ignoreVary: true });
        return hit ?? Response.error();
      }),
  );
});
