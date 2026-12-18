const CACHE_NAME = "iran-market-v3";
const STATIC_ASSETS = [
  "/",
  "/manifest.json",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
];

// S1 — سقف عمر دادهٔ مالی، **مشترک** با frontend/public/golddesk-sw.js.
// این فایل scope "/" دارد و همهٔ صفحه‌های غیر /gold را کنترل می‌کند. چون
// CacheStorage در یک origin بین دو Service Worker مشترک است، اگر روزی این
// شاخه cache-first شود می‌تواند ورودیِ کش‌شده توسط SW طلا (یا نسخهٔ قدیمی
// خودش) را سرو کند. قاعدهٔ ثابت در هر دو فایل:
//   ۱) پاسخ /api/v1/gold/* هرگز از cache خوانده و در cache نوشته نمی‌شود؛
//   ۲) هر کشی از دادهٔ مالی باید همین عدد را رعایت کند.
// تست‌ها: frontend/src/__tests__/GoldSwBoundary.test.ts
const FINANCIAL_MAX_AGE_MS = 300_000;
const GOLD_API_PREFIX = "/api/v1/gold/";

function offlineJson() {
  return new Response(
    JSON.stringify({
      error: "Offline",
      financial_max_age_ms: FINANCIAL_MAX_AGE_MS,
    }),
    { status: 503, headers: { "Content-Type": "application/json" } }
  );
}

self.addEventListener("install", (event) => {
  // Local dev must not stay controlled by a service worker: Turbopack changes
  // chunk URLs on every recompile, so a cached app shell keeps reloading.
  // Unregister on install so an SW left over from an older version removes
  // itself even if the page's JS never gets a chance to run the cleanup.
  const hostname = (self.location && self.location.hostname) || "";
  const isLocalDev = ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
  if (isLocalDev) {
    event.waitUntil(self.registration.unregister());
    return;
  }
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);

  // دادهٔ مالی GoldDesk: همیشه شبکه، هرگز cache (S1).
  if (url.pathname.startsWith(GOLD_API_PREFIX)) {
    event.respondWith(fetch(request).catch(() => offlineJson()));
    return;
  }

  // Network-first for API calls
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(fetch(request).catch(() => offlineJson()));
    return;
  }

  // Navigations and hashed build chunks must never be cache-first: after a
  // deploy the cached shell references chunks that no longer exist, Next
  // reloads, the SW serves the stale shell again — an endless refresh loop.
  // Network first, cache only as an offline fallback.
  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(request, copy)).catch(() => undefined);
          }
          return response;
        })
        .catch(async () => (await caches.match(request)) || (await caches.match("/")) || offlineJson())
    );
    return;
  }

  if (url.pathname.startsWith("/_next/")) {
    event.respondWith(fetch(request).catch(async () => (await caches.match(request)) || Response.error()));
    return;
  }

  // Cache-first for genuinely static assets (icons, manifest, images).
  event.respondWith(
    caches.match(request).then((cached) => cached || fetch(request))
  );
});
