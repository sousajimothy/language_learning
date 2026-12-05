/* Service worker for the phone app shell (issue #33).
 *
 * Only the app's own files under /app/ are cached: network first (so a
 * change on the PC shows up straight away), the cache when offline.  API
 * calls (/queue, /answers) are never cached; answers must reach the DB.
 * Bump VERSION when the list of shell files changes.
 *
 * The Reader (issue #44) is /app/reader/; its /reader/* API calls are POSTs
 * and never cached.  The tutor (issue #45) is /app/tutor/; its /tutor/* calls
 * are never cached either (outside /app/).
 * The word trees (issue #36) live under /app/trees/ and are cached the same
 * way as they are opened.  Files are revalidated with the server on every
 * load (cache: 'no-cache'), so the browser's HTTP cache can't keep serving
 * an old app.js after a deploy.
 */
const VERSION = 'v4';
const CACHE = `phone-shell-${VERSION}`;
const SHELL = [
  './', 'index.html', 'app.js', 'styles.css', 'manifest.json',
  'reader/', 'reader/reader.js', 'reader/reader.css',
  'tutor/', 'tutor/tutor.js', 'tutor/tutor.css',
  'icons/icon-192.png', 'icons/icon-512.png', 'icons/icon-maskable-512.png',
  'icons/apple-touch-icon.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('phone-shell-') && k !== CACHE)
        .map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  const scope = new URL(self.registration.scope);
  if (url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;  // API, fonts

  // A navigation request can't be copied with options; it is revalidated anyway.
  const fresh = req.mode === 'navigate' ? req : new Request(req, { cache: 'no-cache' });
  event.respondWith(
    fetch(fresh)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      })
      .catch(() => caches.match(req, { ignoreSearch: true })
        .then((hit) => hit || (req.mode === 'navigate' ? caches.match('./') : undefined))
        .then((hit) => hit || Response.error())),
  );
});
