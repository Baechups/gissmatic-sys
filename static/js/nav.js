/* Navigasi gaya "Matrix": grup menu bisa dilipat, Favorit, Cari menu (Ctrl+K), tab halaman terakhir.
   Semua preferensi disimpan di localStorage browser masing-masing user (tidak ke server). */
(function () {
  "use strict";
  var KEY_NAV = "erp.nav", KEY_FAV = "erp.fav";

  function load(k, def) { try { return JSON.parse(localStorage.getItem(k)) || def; } catch (e) { return def; } }
  function save(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* mode privat */ } }

  var nav = document.querySelector(".sidebar .nav");
  if (!nav) return;

  /* ---------- grup lipat: simpan buka/tutup, jumlahkan badge saat tertutup ---------- */
  var state = load(KEY_NAV, {});
  nav.querySelectorAll("details[data-g]").forEach(function (d) {
    var sum = d.querySelector(".nav-sum");
    function badge() {
      if (!sum) return;
      var n = 0;
      d.querySelectorAll(".sub .nav-badge").forEach(function (b) { n += parseInt(b.textContent, 10) || 0; });
      sum.textContent = n && !d.open ? n : "";
      sum.classList.toggle("nav-badge", !!(n && !d.open));
    }
    badge();
    d.addEventListener("toggle", function () { state[d.dataset.g] = d.open; save(KEY_NAV, state); badge(); });
  });

  /* ---------- favorit ---------- */
  var favBox = document.getElementById("fav-list");
  var favs = load(KEY_FAV, []);
  var links = Array.prototype.slice.call(nav.querySelectorAll(".sub a"));
  links.forEach(function (a) {
    var st = document.createElement("button");
    st.type = "button"; st.className = "fav-star"; st.title = t("Sematkan di Favorit");
    st.innerHTML = '<svg class="ic"><use href="#i-star"/></svg>';
    st.addEventListener("click", function (e) {
      e.preventDefault(); e.stopPropagation();
      var href = a.getAttribute("href"), i = favs.findIndex(function (f) { return f.href === href; });
      if (i >= 0) favs.splice(i, 1); else favs.push({ href: href, label: badgeless(a) });
      save(KEY_FAV, favs); renderFav();
      if (i < 0 && favBox) favBox.closest("details").open = true;     // baru disematkan: tampilkan
    });
    a.appendChild(st);
  });
  function badgeless(a) {
    var c = a.cloneNode(true);
    c.querySelectorAll(".nav-badge, .fav-star").forEach(function (x) { x.remove(); });
    return c.textContent.replace(/\s+/g, " ").trim();
  }
  function renderFav() {
    if (!favBox) return;
    var on = {}, byHref = {}, renamed = false;
    links.forEach(function (a) { byHref[a.getAttribute("href")] = a; });
    favs.forEach(function (f) {
      on[f.href] = 1;
      var cur = byHref[f.href] && badgeless(byHref[f.href]);       // nama menu diganti (mis. Kirim Barang → Transfer Antar Cabang)
      if (cur && cur !== f.label) { f.label = cur; renamed = true; }
    });
    if (renamed) save(KEY_FAV, favs);
    links.forEach(function (a) { a.classList.toggle("is-fav", !!on[a.getAttribute("href")]); });
    if (!favs.length) { favBox.innerHTML = '<p class="fav-hint">' + t("Klik ☆ di samping menu untuk menyematkannya di sini.") + '</p>'; return; }
    favBox.innerHTML = "";
    var cur = location.pathname + location.search;
    favs.forEach(function (f) {
      var a = document.createElement("a");
      a.href = f.href; a.textContent = f.label;
      if (f.href === cur || (f.href.indexOf("?") < 0 && f.href === location.pathname)) a.className = "active";
      favBox.appendChild(a);
    });
  }
  renderFav();

  /* ---------- cari menu (Ctrl+K) ---------- */
  var pal = document.getElementById("palette");
  if (pal) {
    var input = pal.querySelector("input"), list = pal.querySelector(".palette-list"), sel = 0, shown = [];
    var all = [];
    nav.querySelectorAll("a.top, .sub a").forEach(function (a) {
      if (a.closest("#fav-list")) return;
      var g = a.closest("details[data-g]");
      all.push({ href: a.getAttribute("href"), label: badgeless(a),
                 group: g ? g.querySelector("summary span").textContent.trim() : "" });
    });
    var norm = function (t) { return t.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, ""); };
    function render() {
      var q = norm(input.value.trim());
      shown = all.filter(function (it) { return !q || norm(it.label + " " + it.group).indexOf(q) >= 0; }).slice(0, 12);
      sel = Math.min(sel, Math.max(shown.length - 1, 0));
      list.innerHTML = shown.length ? "" : '<li class="none">' + t("Menu tidak ditemukan.") + '</li>';
      shown.forEach(function (it, i) {
        var li = document.createElement("li");
        li.className = i === sel ? "on" : "";
        li.setAttribute("role", "option");
        li.innerHTML = "<span></span><small></small>";
        li.firstChild.textContent = it.label; li.lastChild.textContent = it.group;
        li.addEventListener("mousedown", function (e) { e.preventDefault(); location.href = it.href; });
        list.appendChild(li);
      });
    }
    function open() { pal.hidden = false; input.value = ""; sel = 0; render(); input.focus(); document.body.classList.remove("nav-open"); }
    function close() { pal.hidden = true; }
    document.addEventListener("click", function (e) {
      if (e.target.closest("[data-palette]")) { e.preventDefault(); open(); }
      else if (!pal.hidden && !e.target.closest(".palette-box")) close();
    });
    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.hidden ? open() : close(); return; }
      if (pal.hidden) return;
      if (e.key === "Escape") close();
      else if (e.key === "ArrowDown") { sel = Math.min(sel + 1, shown.length - 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); render(); e.preventDefault(); }
      else if (e.key === "Enter" && shown[sel]) location.href = shown[sel].href;
    });
    input.addEventListener("input", function () { sel = 0; render(); });
  }

  /* ---------- mode terang / gelap ---------- */
  var root = document.documentElement;
  function syncTheme() {
    var dark = root.dataset.theme === "dark";
    document.querySelectorAll("[data-theme-set]").forEach(function (b) {
      b.setAttribute("aria-pressed", String((b.dataset.themeSet === "dark") === dark));
    });
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-theme-set]");
    if (!b) return;
    if (b.dataset.themeSet === "dark") root.dataset.theme = "dark"; else delete root.dataset.theme;
    try { localStorage.setItem("erp.theme", b.dataset.themeSet); } catch (err) { /* mode privat */ }
    syncTheme();
    window.dispatchEvent(new Event("themechange"));
  });
  syncTheme();

  /* ---------- menu profil: tutup saat klik di luar ---------- */
  document.addEventListener("click", function (e) {
    document.querySelectorAll(".user-menu[open]").forEach(function (d) { if (!d.contains(e.target)) d.open = false; });
  });
})();
