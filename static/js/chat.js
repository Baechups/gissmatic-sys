/* Chat antar pengguna (v1.10.90): ikon chat di bar atas → panel. Saat panel terbuka, pesan diambil tiap 5 detik;
   saat tertutup, hanya angka belum dibaca tiap 30 detik. Berhenti saat tab tidak terlihat. */
(function () {
  "use strict";
  var btn = document.querySelector(".chat-btn[data-url]"), box = document.getElementById("chat");
  if (!btn || !box) return;
  var body = box.querySelector(".chat-body"), form = box.querySelector("form.chat-in"), ta = form.querySelector("textarea"),
    note = box.querySelector(".chat-h small"), room = "all", sig = "", busy = false;
  try { room = localStorage.getItem("erp.chat.room") || "all"; } catch (e) {}

  function setBadge(n) {
    var b = btn.querySelector(".bell-badge");
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement("span"); b.className = "bell-badge"; btn.appendChild(b); }
    b.textContent = n;
  }
  function list() { return body.querySelector(".chat-list"); }
  function atBottom() { var l = list(); return !l || l.scrollHeight - l.scrollTop - l.clientHeight < 60; }
  function toBottom() { var l = list(); if (l) l.scrollTop = l.scrollHeight; }
  function say(t) { note.textContent = t || ""; note.classList.toggle("err", !!t); }

  function draw(j, force) {
    if (!j || j.error) { say(j && j.error ? j.error : t("Gagal memuat. Coba lagi.")); return; }
    setBadge(j.badge);
    if (j.room !== room) { room = j.room; force = true; }
    form.room.value = room; ta.placeholder = tf("Tulis pesan ke {0}…", j.label);
    if (j.sig === sig && !force) return;
    var stick = force || atBottom();
    sig = j.sig; body.innerHTML = j.html;
    if (stick) toBottom();
  }
  function get(url) { return fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }); }
  function post(url, data) {
    return fetch(url, { method: "POST", body: data, credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { return r.json(); });
  }
  function load(force) {
    if (busy) return;
    busy = true;
    get(btn.dataset.url + "?room=" + encodeURIComponent(room))
      .then(function (j) { say(""); draw(j, force); })
      .catch(function () { say(t("Gagal memuat. Coba lagi.")); })
      .then(function () { busy = false; });
  }
  function open() { box.hidden = false; btn.setAttribute("aria-expanded", "true"); load(true); ta.focus(); }
  function close() { box.hidden = true; btn.setAttribute("aria-expanded", "false"); }

  btn.addEventListener("click", function () { if (box.hidden) open(); else close(); });
  box.querySelector(".x").addEventListener("click", close);
  /* v1.10.97: notifikasi chat di HP diketuk → ?chat=<ruang> membuka panel di ruang itu (ruang tak dikenal → server pilih "Semua") */
  var want = /[?&]chat=([a-z0-9]{1,12})(?:&|$)/.exec(location.search);
  if (want) { room = want[1]; open(); try { history.replaceState(null, "", location.pathname); } catch (er) {} }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !box.hidden) close(); });

  body.addEventListener("click", function (e) {
    var t = e.target.closest("[data-room]"), d = e.target.closest("[data-del]");
    if (t) {
      room = t.dataset.room;
      try { localStorage.setItem("erp.chat.room", room); } catch (er) {}
      load(true);
    } else if (d && window.confirm(window.t("Hapus pesan ini?"))) {
      var fd = new FormData(); fd.append("csrfmiddlewaretoken", form.csrfmiddlewaretoken.value);
      post(form.dataset.del.replace("/0/", "/" + d.dataset.del + "/"), fd).then(function (j) { draw(j); }).catch(function () { say(window.t("Gagal menghapus.")); });
    }
  });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var text = ta.value.trim();
    if (!text) return;
    var fd = new FormData(form);
    ta.value = ""; ta.style.height = "";
    post(form.action, fd).then(function (j) {
      if (j.error) { ta.value = text; say(j.error); return; }
      say(""); draw(j, true);
    }).catch(function () { ta.value = text; say(t("Gagal mengirim. Coba lagi.")); });
  });
  ta.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  ta.addEventListener("input", function () { ta.style.height = ""; ta.style.height = Math.min(ta.scrollHeight, 120) + "px"; });

  setInterval(function () { if (!document.hidden && !box.hidden) load(false); }, 5000);
  setInterval(function () {
    if (document.hidden || !box.hidden) return;
    get(btn.dataset.count).then(function (j) { setBadge(j.badge); }).catch(function () {});
  }, 30000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden && !box.hidden) load(false); });
})();
