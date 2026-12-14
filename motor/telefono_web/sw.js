/* Service worker: guarda la «carcasa» de la app para que abra al instante e instalable. Nunca guarda /api ni /ws. */
const CACHE = 'jarvis-v4.9';   // subir al cambiar archivos de la carcasa (p. ej. el logo): el teléfono los vuelve a bajar
const CASCARA = ['/', '/index.html', '/app.css', '/app.js', '/tarjetas.js', '/manifest.webmanifest', '/logo-IA-original.jpg', '/logo-IA.png',
                 '/orbitron.woff2', '/icono-192.png', '/icono-512.png'];
self.addEventListener('install', (e) => { e.waitUntil(caches.open(CACHE).then((c) => c.addAll(CASCARA)).then(() => self.skipWaiting())); });
self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET' || u.pathname.startsWith('/api') || u.pathname === '/ws') return;
  // El manifiesto con código de traspaso (iPhone) y las páginas con ?t= / ?abrir= nunca se guardan: son de un solo uso.
  const unico = u.search.length > 0;
  // Red primero (siempre la versión nueva del PC); si no hay red, la guardada.
  e.respondWith(fetch(e.request).then((r) => {
    if (!unico && r.ok) { const c = r.clone(); caches.open(CACHE).then((k) => k.put(e.request, c)); }
    return r;
  }).catch(() => caches.match(unico ? u.pathname : e.request).then((r) => r || caches.match('/index.html'))));
});
