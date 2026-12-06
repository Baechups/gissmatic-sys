/* v1.10.78: booking customer di form Barang masuk.
   Tiap sel .bk-cell (satu per baris barang) menyimpan daftar [{c: customer, q: qty}] sebagai JSON di input hidden .js-book;
   tombol "+ Booking customer" menambah baris customer + qty, di bawahnya ringkasan dibooking / sisa stok bebas. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-receipt-book]");
  if (!form) return;

  function num(v) { var x = parseFloat(String(v || "").replace(",", ".")); return isNaN(x) ? 0 : x; }
  function fmt(x) { return String(Math.round(x * 100) / 100); }

  function qtyInput(cell) {
    return cell.closest("tr").querySelector("input[name$='-qty']");
  }

  function save(cell) {
    var rows = Array.prototype.map.call(cell.querySelectorAll(".bk-row"), function (r) {
      return { c: r.querySelector(".bk-c").value.trim(), q: r.querySelector(".bk-q").value.trim() };
    }).filter(function (r) { return r.c || r.q; });
    cell.querySelector(".js-book").value = rows.length ? JSON.stringify(rows) : "";
    summary(cell, rows);
  }

  function summary(cell, rows) {
    var out = cell.querySelector(".bk-sum");
    var got = num(qtyInput(cell) && qtyInput(cell).value);
    var booked = rows.reduce(function (s, r) { return s + num(r.q); }, 0);
    out.classList.toggle("err", booked > got);
    if (!rows.length) { out.textContent = ""; return; }
    out.textContent = booked > got
      ? tf("Dibooking {0} — melebihi qty masuk {1}", fmt(booked), fmt(got))
      : tf("Dibooking {0} · sisa stok bebas {1}", fmt(booked), fmt(got - booked));
  }

  function addRow(cell, c, q) {
    var r = document.createElement("div");
    r.className = "bk-row";
    r.innerHTML = '<input class="input bk-c" type="text" maxlength="200" placeholder="' + t("Nama customer") + '" aria-label="Customer">' +
      '<input class="input num bk-q" type="number" min="0" step="1" placeholder="Qty" aria-label="' + t("Qty booking") + '">' +
      '<button type="button" class="bk-x" title="' + t("Hapus booking") + '" aria-label="' + t("Hapus booking") + '">✕</button>';
    r.querySelector(".bk-c").value = c || "";
    r.querySelector(".bk-q").value = q || "";
    cell.querySelector(".bk-list").appendChild(r);
    return r;
  }

  function init(cell) {
    if (cell.dataset.ready) return;
    cell.dataset.ready = "1";
    var rows = [];
    try { rows = JSON.parse(cell.querySelector(".js-book").value || "[]"); } catch (e) { rows = []; }
    (Array.isArray(rows) ? rows : []).forEach(function (r) { addRow(cell, r && r.c, r && r.q); });
    summary(cell, Array.isArray(rows) ? rows : []);
  }

  function initAll() { form.querySelectorAll(".bk-cell").forEach(init); }
  initAll();

  form.addEventListener("click", function (e) {
    var add = e.target.closest(".bk-add");
    if (add) {
      e.preventDefault();
      var cell = add.closest(".bk-cell");
      var q = qtyInput(cell);
      var r = addRow(cell, "", "");
      // booking pertama: qty awal = qty masuk baris ini (tinggal dikurangi bila sebagian)
      if (cell.querySelectorAll(".bk-row").length === 1 && q && num(q.value) > 0) r.querySelector(".bk-q").value = q.value;
      r.querySelector(".bk-c").focus();
      save(cell);
      return;
    }
    var x = e.target.closest(".bk-x");
    if (x) {
      e.preventDefault();
      var c2 = x.closest(".bk-cell");
      x.closest(".bk-row").remove();
      save(c2);
      return;
    }
    if (e.target.closest("[data-add-row]")) setTimeout(initAll, 0);   // baris barang baru dari formset
  });

  form.addEventListener("input", function (e) {
    var cell = e.target.closest(".bk-cell");
    if (cell) { save(cell); return; }
    if (/-qty$/.test(e.target.name || "")) {
      var c = e.target.closest("tr").querySelector(".bk-cell");
      if (c) save(c);
    }
  });
})();
