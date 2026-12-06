/* Notifikasi push di HP (v1.10.97): mendaftarkan service worker (/sw.js) dan mengurus saklar "Notifikasi di HP ini"
   di halaman Profil. Langganan disimpan server per HP; saat user lain login di HP yang sama, langganannya ikut pindah. */
(function () {
  "use strict";
  var me = document.currentScript, box = document.getElementById("push-box");
  var state = box && box.querySelector("[data-push-state]"), btn = box && box.querySelector("[data-push-btn]");
  var ok = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function paint(text, label, cls) {
    if (!box) return;
    state.textContent = text;
    btn.hidden = !label; btn.style.display = label ? "" : "none";      /* .btn menimpa [hidden] */
    if (label) { btn.textContent = label; btn.className = "btn " + cls; btn.disabled = false; }
  }
  if (!ok) { paint(t("Browser ini tidak mendukung notifikasi. Pakai aplikasi ERP Gissmatic atau Chrome di HP."), "", ""); return; }

  function token() { var i = document.querySelector("input[name=csrfmiddlewaretoken]"); return i ? i.value : ""; }
  function post(url, data) {
    return fetch(url, { method: "POST", credentials: "same-origin", body: JSON.stringify(data),
      headers: { "Content-Type": "application/json", "X-CSRFToken": token() } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); });
  }
  function bytes(b64) {
    var s = atob((b64 + "===".slice((b64.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/")), a = new Uint8Array(s.length);
    for (var i = 0; i < s.length; i++) a[i] = s.charCodeAt(i);
    return a;
  }
  function remember(v) { try { if (v) localStorage.setItem("erp.push.sid", v); else localStorage.removeItem("erp.push.sid"); } catch (e) {} }
  function known() { try { return localStorage.getItem("erp.push.sid"); } catch (e) { return null; } }
  function show(sub) {
    if (Notification.permission === "denied") {
      paint(t("Izin notifikasi ditolak di HP ini. Buka Pengaturan HP → Aplikasi → ERP Gissmatic (atau Chrome) → Notifikasi → izinkan, lalu buka halaman ini lagi."), "", "");
    } else if (sub) {
      paint(t("Aktif di HP ini."), t("Matikan notifikasi"), "");
    } else {
      paint(t("Belum aktif di HP ini."), t("Aktifkan notifikasi"), "btn-primary");
    }
  }

  var reg = navigator.serviceWorker.register("/sw.js");
  reg.then(function (r) { return r.pushManager.getSubscription(); }).then(function (sub) {
    show(sub);
    /* HP ini sudah berlangganan tetapi sesi login berganti → daftarkan ke user yang sekarang login */
    if (sub && me.dataset.sid && known() !== me.dataset.sid) {
      post(me.dataset.sub, sub.toJSON()).then(function () { remember(me.dataset.sid); }).catch(function () {});
    }
  }).catch(function () { paint(t("Notifikasi tidak bisa disiapkan di browser ini."), "", ""); });

  if (!btn) return;
  btn.addEventListener("click", function () {
    btn.disabled = true;
    reg.then(function (r) {
      return r.pushManager.getSubscription().then(function (sub) {
        if (sub) {                                                       /* matikan */
          return post(me.dataset.unsub, { endpoint: sub.endpoint }).catch(function () {})
            .then(function () { return sub.unsubscribe(); }).then(function () { remember(""); show(null); });
        }
        return Notification.requestPermission().then(function (p) {      /* nyalakan */
          if (p !== "granted") { show(null); return; }
          return r.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(box.dataset.key) })
            .then(function (s) { return post(me.dataset.sub, s.toJSON()).then(function () { remember(me.dataset.sid); show(s); }); });
        });
      });
    }).catch(function () { paint(t("Gagal mengubah notifikasi. Periksa koneksi internet, lalu coba lagi."), t("Coba lagi"), "btn-primary"); });
  });
})();
