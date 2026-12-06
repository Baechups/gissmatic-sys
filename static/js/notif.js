/* Panel notifikasi lonceng (v1.10.7): klik lonceng → isi panel dimuat dari /notifikasi/panel/; angka lonceng
   diperbarui tiap 1 menit (berhenti saat tab tidak terlihat). Tanpa JS, lonceng tetap membuka halaman Pengingat. */
(function () {
  "use strict";
  var bell = document.querySelector(".bell[data-panel]"), box = document.getElementById("ntf");
  if (!bell || !box) return;
  var tab = "transfer";
  function setBadge(n) {
    var b = bell.querySelector(".bell-badge");
    if (!n) { if (b) b.remove(); return; }
    if (!b) { b = document.createElement("span"); b.className = "bell-badge"; bell.appendChild(b); }
    b.textContent = n;
  }
  function showTab(name) {
    tab = name;
    box.querySelectorAll("[data-tab]").forEach(function (t) { t.classList.toggle("on", t.dataset.tab === name); });
    box.querySelectorAll("[data-pane]").forEach(function (p) { p.hidden = p.dataset.pane !== name; });
  }
  function load() {
    fetch(bell.dataset.panel, { credentials: "same-origin" })
      .then(function (r) { return r.text(); })
      .then(function (h) {
        box.innerHTML = h; showTab(tab);
        var b = box.querySelector("[data-badge]");
        if (b) setBadge(parseInt(b.dataset.badge, 10) || 0);
      }).catch(function () {});
  }
  function close() { box.hidden = true; bell.setAttribute("aria-expanded", "false"); }
  bell.addEventListener("click", function (e) {
    e.preventDefault();
    if (box.hidden) { box.hidden = false; bell.setAttribute("aria-expanded", "true"); box.innerHTML = '<p class="ntf-empty">' + t("Memuat…") + '</p>'; load(); }
    else close();
  });
  document.addEventListener("click", function (e) { if (!box.hidden && !e.target.closest(".ntf-wrap")) close(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !box.hidden) close(); });
  box.addEventListener("click", function (e) {
    var t = e.target.closest("[data-tab]");
    if (t) { e.preventDefault(); showTab(t.dataset.tab); }
  });
  box.addEventListener("submit", function (e) {
    var f = e.target.closest("form.js-readall");
    if (!f) return;
    e.preventDefault();
    fetch(f.action, { method: "POST", body: new FormData(f), credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(load).catch(function () {});
  });
  function poll() {
    if (document.hidden || !box.hidden) return;
    fetch(bell.dataset.count, { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) { if (j) setBadge(j.badge); }).catch(function () {});
  }
  setInterval(poll, 60000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
})();
