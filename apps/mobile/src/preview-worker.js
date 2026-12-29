self.addEventListener("install", (event) => {
  // An open preview tab can survive several builds. Switch only once the
  // complete new shell is cached, without interrupting a current exercise.
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("deeptutor-preview-") && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== location.origin || event.request.method !== "GET") return;
  const key = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
  if (FILES.includes(key)) {
    event.respondWith(caches.open(CACHE).then(async (cache) =>
      (await cache.match(key)) ?? fetch(event.request)
    ));
  }
});
