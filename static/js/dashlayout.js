/* Dashboard bisa diatur sendiri (v1.10.23): tahan kartu ±0,4 detik lalu geser; klik cepat tetap membuka link.
   Menu ⋯ = ukuran Kecil/Sedang/Lebar, hapus dari dashboard, kembalikan bawaan. v1.10.65: panel "Atur widget"
   (#wpick) + petak "+ Tambah widget" untuk menyalakan/mematikan widget. Disimpan per user lewat POST ke data-save
   sebagai {show: [kunci tampil, urut], size: {kunci: 1-3}}. */
(function () {
  "use strict";
  var grid = document.getElementById("dwg");
  if (!grid) return;
  var HOLD = 400, SLOP = 8;
  var SIZES = [[1, t("Kecil")], [2, t("Sedang")], [3, t("Lebar")]];

  function cards() { return Array.prototype.slice.call(grid.querySelectorAll(":scope > .dw")); }
  var pick = document.getElementById("wpick");

  function save(extra) {
    var body = extra;
    if (!body) {
      var show = [], size = {};
      cards().forEach(function (c) { show.push(c.dataset.w); size[c.dataset.w] = +c.dataset.s; });
      body = { show: show, size: size };
    }
    return fetch(grid.dataset.save, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": grid.dataset.csrf },
      body: JSON.stringify(body)
    }).then(function (r) { if (!r.ok) throw r; return r; })
      .catch(function () { alert(t("Susunan dashboard gagal disimpan. Coba muat ulang halaman.")); throw new Error("save"); });
  }
  function redraw() { window.dispatchEvent(new Event("resize")); }

  /* ---------- menu ⋯ ---------- */
  var openMenu = null;
  function closeMenu() {
    if (!openMenu) return;
    openMenu.parentNode.classList.remove("menu-open");
    openMenu.remove(); openMenu = null;
  }
  function showMenu(card) {
    closeMenu();
    var m = document.createElement("div");
    m.className = "dw-menu"; m.setAttribute("role", "menu");
    var h = '<div class="dm-k">' + t("Ukuran") + '</div><div class="dm-sz">';
    SIZES.forEach(function (s) { h += '<button type="button" data-size="' + s[0] + '"' + (+card.dataset.s === s[0] ? ' class="on"' : "") + ">" + s[1] + "</button>"; });
    h += '</div><hr><button type="button" class="dm-act" data-act="hide">' + t("Hapus dari dashboard") + '</button>' +
         '<button type="button" class="dm-act" data-act="reset">' + t("Kembalikan ke bawaan") + '</button>';
    m.innerHTML = h;
    card.appendChild(m); card.classList.add("menu-open"); openMenu = m;
    m.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      e.stopPropagation();
      if (b.dataset.size) {
        card.dataset.s = b.dataset.size; closeMenu(); save(); redraw();
      } else if (b.dataset.act === "hide") {
        closeMenu(); card.remove(); syncPick(); save(); redraw();
      } else if (b.dataset.act === "reset") {
        resetAll();
      }
    });
  }
  cards().forEach(function (c) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "dw-more"; b.title = t("Atur kartu"); b.setAttribute("aria-label", t("Atur kartu") + " " + c.dataset.label);
    b.textContent = "⋯";
    c.insertBefore(b, c.firstChild);
  });
  grid.addEventListener("click", function (e) {
    var b = e.target.closest(".dw-more");
    if (!b) return;
    e.preventDefault();
    var card = b.parentNode;
    if (openMenu && openMenu.parentNode === card) closeMenu(); else showMenu(card);
  });
  document.addEventListener("click", function (e) { if (openMenu && !e.target.closest(".dw-menu, .dw-more")) closeMenu(); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { closeMenu(); closePick(); if (drag) finish(true); } });

  /* ---------- panel Atur widget ---------- */
  function resetAll() {
    if (!confirm(t("Kembalikan dashboard ke tampilan bawaan?"))) return;
    save({ reset: true }).then(function () { location.reload(); });
  }
  function syncPick() {   // centang di panel mengikuti kartu yang tampil
    if (!pick) return;
    var on = {};
    cards().forEach(function (c) { on[c.dataset.w] = 1; });
    pick.querySelectorAll(".tg").forEach(function (t) { t.checked = !!on[t.dataset.key]; });
  }
  function closePick() { if (pick) pick.hidden = true; }
  document.addEventListener("click", function (e) {
    if (!pick) return;
    if (e.target.closest("[data-wpick]")) { e.preventDefault(); closeMenu(); pick.hidden = !pick.hidden; return; }
    if (e.target.closest("[data-wpick-close]")) { closePick(); return; }
    if (e.target.closest("[data-wpick-reset]")) { resetAll(); return; }
    if (!pick.hidden && !e.target.closest("#wpick")) closePick();
  });
  if (pick) pick.addEventListener("change", function (e) {
    var t = e.target.closest(".tg");
    if (!t) return;
    var card = grid.querySelector(':scope > .dw[data-w="' + t.dataset.key + '"]');
    if (t.checked) {
      // widget baru dirender server → simpan di urutan terakhir lalu muat ulang
      var show = [], size = {};
      cards().forEach(function (c) { show.push(c.dataset.w); size[c.dataset.w] = +c.dataset.s; });
      show.push(t.dataset.key);
      try { sessionStorage.setItem("erp.wpick", "1"); } catch (_) {}   // panel tetap terbuka setelah muat ulang
      save({ show: show, size: size }).then(function () { location.reload(); });
    } else if (card) {
      card.remove(); save(); redraw();
    }
  });
  try { if (pick && sessionStorage.getItem("erp.wpick")) { sessionStorage.removeItem("erp.wpick"); pick.hidden = false; } } catch (_) {}

  /* ---------- tahan lalu geser ---------- */
  var press = null, drag = null;
  var NO_DRAG = "button, input, select, textarea, label, form, .dw-menu, .mx-seg, .mx-legend";

  grid.addEventListener("pointerdown", function (e) {
    if (e.button !== 0 || drag) return;
    var card = e.target.closest(".dw");
    if (!card || card.parentNode !== grid || e.target.closest(NO_DRAG)) return;
    press = { card: card, x: e.clientX, y: e.clientY, id: e.pointerId };
    card.classList.add("lifting");
    press.timer = setTimeout(function () { lift(press); }, HOLD);
  });
  function cancelPress() {
    if (!press) return;
    clearTimeout(press.timer); press.card.classList.remove("lifting"); press = null;
  }

  function lift(p) {
    press = null;
    var card = p.card, r = card.getBoundingClientRect();
    p.card.classList.remove("lifting");
    closeMenu();
    var ph = document.createElement("div");
    ph.className = "dw-ph"; ph.dataset.s = card.dataset.s; ph.textContent = t("Lepas di sini");
    ph.style.height = r.height + "px";
    drag = { card: card, ph: ph, dx: p.x - r.left, dy: p.y - r.top, x: p.x, y: p.y, home: card.nextSibling };
    grid.insertBefore(ph, card);
    card.classList.add("dragging");
    card.style.width = r.width + "px"; card.style.height = r.height + "px";
    place();
    document.body.classList.add("dw-busy");
    if (window.getSelection) window.getSelection().removeAllRanges();
    if (navigator.vibrate) try { navigator.vibrate(15); } catch (_) {}
    scrollLoop();
  }
  function place() {
    drag.card.style.left = (drag.x - drag.dx) + "px";
    drag.card.style.top = (drag.y - drag.dy) + "px";
  }
  function reorder() {
    var under = document.elementFromPoint(drag.x, drag.y);
    if (!under || under.closest(".dw-ph")) return;
    var target = under.closest(".dw");
    if (target && target.parentNode === grid && target !== drag.card) {
      var r = target.getBoundingClientRect(), g = grid.getBoundingClientRect();
      var wide = r.width > g.width * 0.9;
      var after = wide ? drag.y > r.top + r.height / 2 : drag.x > r.left + r.width / 2;
      grid.insertBefore(drag.ph, after ? target.nextSibling : target);
    } else if (under === grid || !grid.contains(under)) {
      var last = cards().filter(function (c) { return c !== drag.card; }).pop();
      if (last && drag.y > last.getBoundingClientRect().bottom) grid.appendChild(drag.ph);
    }
  }
  function move(x, y) {
    if (press) {
      if (Math.abs(x - press.x) > SLOP || Math.abs(y - press.y) > SLOP) cancelPress();
      return;
    }
    if (!drag) return;
    drag.x = x; drag.y = y;
    place(); reorder();
  }
  function scrollLoop() {
    if (!drag) return;
    var edge = 70, h = window.innerHeight;
    if (drag.y < edge) window.scrollBy(0, -Math.ceil((edge - drag.y) / 4));
    else if (drag.y > h - edge) window.scrollBy(0, Math.ceil((drag.y - (h - edge)) / 4));
    requestAnimationFrame(scrollLoop);
  }
  function finish(cancel) {
    var d = drag; drag = null;
    document.body.classList.remove("dw-busy");
    d.card.classList.remove("dragging");
    d.card.style.left = d.card.style.top = d.card.style.width = d.card.style.height = "";
    if (cancel) grid.insertBefore(d.card, d.home && d.home.parentNode === grid ? d.home : d.ph);
    else grid.insertBefore(d.card, d.ph);
    d.ph.remove();
    var add = grid.querySelector(":scope > .dw-add");
    if (add) grid.appendChild(add);   // petak "+ Tambah widget" selalu paling akhir
    // klik yang menyusul pelepasan jangan membuka link di kartu
    var stop = function (e) { e.preventDefault(); e.stopPropagation(); };
    document.addEventListener("click", stop, true);
    setTimeout(function () { document.removeEventListener("click", stop, true); }, 50);
    if (!cancel) { save(); redraw(); }
  }

  document.addEventListener("pointermove", function (e) { move(e.clientX, e.clientY); });
  document.addEventListener("touchmove", function (e) {
    if (drag) { e.preventDefault(); var t = e.touches[0]; move(t.clientX, t.clientY); }
  }, { passive: false });
  document.addEventListener("pointerup", function () { cancelPress(); if (drag) finish(false); });
  document.addEventListener("touchend", function () { cancelPress(); if (drag) finish(false); });
  document.addEventListener("pointercancel", function () { if (!drag) cancelPress(); });  // saat menyeret di HP, tunggu touchend
  grid.addEventListener("contextmenu", function (e) { if (press || drag) e.preventDefault(); });
  grid.addEventListener("dragstart", function (e) { if (e.target.closest && e.target.closest(".dw")) e.preventDefault(); });
})();
