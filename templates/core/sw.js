/* Service worker ERP Gissmatic (v1.10.97): hanya untuk notifikasi push. Tidak menyimpan halaman — data selalu dari server. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });

self.addEventListener("push", function (e) {
  var d = {};
  try { d = e.data ? e.data.json() : {}; } catch (er) {}
  var opt = { body: d.body || "", data: { url: d.url || "/" }, icon: "/static/img/app-192.png", badge: "/static/img/app-badge.png" };
  if (d.tag) { opt.tag = d.tag; opt.renotify = true; }
  e.waitUntil(self.registration.showNotification(d.title || "ERP Gissmatic", opt));
});

self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var url = new URL((e.notification.data && e.notification.data.url) || "/", self.location.origin);
  if (url.origin !== self.location.origin) url = new URL("/", self.location.origin);
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      if ("navigate" in list[i]) return list[i].focus().then(function (c) { return c.navigate(url.href); });
    }
    return self.clients.openWindow(url.href);
  }));
});
