// Editor penawaran: pencarian barang, total baris, label stok otomatis.
(function () {
  "use strict";
  var ed = document.getElementById("q-editor");
  if (!ed) return;
  var searchUrl = ed.dataset.searchUrl;
  var whCodes = JSON.parse(document.getElementById("wh-codes").textContent);
  var tbody = ed.querySelector("tbody");
  var totalForms = document.getElementById("id_lines-TOTAL_FORMS");
  var tmpl = document.getElementById("line-template").innerHTML;
  var info = {};  // sku -> info barang
  var shipEl = document.getElementById("id_shipping_cost");
  var SET = window.ERPSet;             // barang 1 set (v1.10.56)
  var pricer = window.ERPPrice.bind({ root: tbody, rowSel: "tr.line", rateEl: document.getElementById("id_eur_rate"),
    levelEl: document.getElementById("id_price_level"), minusEl: document.getElementById("id_price_minus"),
    upEl: document.getElementById("id_price_up"),
    factorEl: document.getElementById("id_price_factor"), step: (document.getElementById("price-calc") || {dataset: {}}).dataset.step || 5,
    roundTo: ed.dataset.round, onChange: function () { recalc(); } });

  function num(v) { var x = parseFloat(String(v || "").replace(",", ".")); return isNaN(x) ? 0 : x; }
  function fmt(n) { return n.toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function esc(t) { var d = document.createElement("div"); d.textContent = t == null ? "" : String(t); return d.innerHTML; }

  // Label di kolom STOCK surat (ikut dicetak)
  // Stok bebas gudang = stok − booking penawaran − jatah pesanan indent yang belum dikirim (v1.10.58, sama seperti
  // form penjualan: barang indent yang sudah datang bukan stok bebas)
  function freeQty(it, wid) {
    return num((it.stock || {})[wid]) - num((it.booked || {})[wid]) - num((it.indent || {})[wid]);
  }
  function stockLabel(it, qty) {
    var best = null;
    Object.keys(it.stock || {}).forEach(function (wid) {
      var w = whCodes[wid]; if (!w) return;
      var s = freeQty(it, wid);
      if (s >= (qty || 1) && (!best || s > best.s)) best = { s: s, code: w.code };
    });
    return best ? ("READY " + best.code).trim() : "INDENT";
  }

  // Rincian stok per gudang untuk marketing (TIDAK dicetak di penawaran)
  var whOrder = Object.keys(whCodes).sort(function (a, b) {
    var x = whCodes[a], y = whCodes[b];
    return x.code === y.code ? 0 : (x.code === "JKT" ? -1 : 1);
  });
  function fmtQty(n) { return (Math.round(n * 100) / 100).toLocaleString("en-SG"); }
  function stockParts(it) {
    return whOrder.map(function (wid) {
      var b = num((it.booked || {})[wid]), d = num((it.indent || {})[wid]);
      return { label: whCodes[wid].label, q: Math.max(freeQty(it, wid), 0), b: b, d: d };
    });
  }
  function stockHtml(it) {
    if (it.new) return '<span class="st-none">' + t("Belum di katalog") + ' · INDENT</span>';
    return stockParts(it).map(function (p) {
      return '<span class="st ' + (p.q > 0 ? "st-ok" : "st-zero") + '">' +
        esc(p.label) + " <b>" + fmtQty(p.q) + "</b>" + (p.b ? ' <small title="' + t("Stok dibooking penawaran lain") + '">(' + fmtQty(p.b) + " booking)</small>" : "") +
        (p.d ? ' <small title="' + t("Barang sudah datang, jatah pesanan indent yang belum dikirim") + '">(' + fmtQty(p.d) + " " + t("untuk pesanan indent") + ")</small>" : "") + "</span>";
    }).join(" ");
  }
  function setHint(tr, it) {
    var h = tr.querySelector(".js-stock-hint");
    if (!h) {
      h = document.createElement("div"); h.className = "stock-hint js-stock-hint";
      h.title = t("Info stok untuk marketing — tidak dicetak di penawaran");
      tr.querySelector(".ac").appendChild(h);
    }
    h.innerHTML = it ? stockHtml(it) : "";
    var n = tr.querySelector(".js-stock-note");                // catatan gudang (segel buka, bekas demo…)
    if (it && it.note) {
      if (!n) { n = document.createElement("div"); n.className = "stock-note js-stock-note"; h.insertAdjacentElement("afterend", n); }
      n.textContent = "⚠ " + t("Catatan gudang") + ": " + it.note;
    } else if (n) { n.remove(); }
  }

  function rowQty(tr) { return num(tr.querySelector(".js-qty").value) * (SET.isPart(tr) ? SET.setQty(tbody, tr) : 1); }
  function recalc() {
    var tot = 0;
    tbody.querySelectorAll("tr.line").forEach(function (tr) {
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del && del.checked) { tr.style.display = "none"; return; }
      if (SET.isPart(tr)) {          // komponen set: harga ikut baris set; label stok dari qty total komponen
        var it = info[tr.querySelector(".js-qp").value];
        if (it && !tr.dataset.stockManual) tr.querySelector(".js-stock").value = stockLabel(it, rowQty(tr));
        return;
      }
      var t = (Math.round((num(tr.querySelector(".js-qty").value) * num(tr.querySelector(".js-price").value)) * 100) / 100);
      tr.querySelector(".js-line-total").textContent = fmt(t);
      tot += t;
    });
    // STOCK baris set (dicetak) = INDENT bila ada komponen indent — kecuali STOCK diketik sendiri
    tbody.querySelectorAll("tr.line:not(.set-part)").forEach(function (tr) {
      var st = tr.querySelector(".js-stock");
      if (!tr.dataset.stockManual && /^READY/.test(st.value) && SET.parts(tbody, tr).some(function (p) { return /^INDENT/.test(p.querySelector(".js-stock").value); }))
        st.value = "INDENT";
    });
    SET.refresh(tbody);
    var ship = shipEl ? (Math.round((num(shipEl.value)) * 100) / 100) : 0;
    var rp = function (n) { return "S$ " + (n).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); };
    document.getElementById("q-sub").textContent = rp(tot);
    document.getElementById("q-ship").textContent = rp(ship);
    document.getElementById("q-ship-row").style.display = ship ? "" : "none";
    document.getElementById("q-ship-row2").style.display = ship ? "" : "none";
    document.getElementById("q-total").textContent = rp(tot + ship);
  }

  function bindRow(tr) {
    var inp = tr.querySelector(".js-type"), list = tr.querySelector(".ac-list"), hid = tr.querySelector(".js-qp");
    var timer = null, items = [], active = -1, reqNo = 0;
    function close() { list.hidden = true; active = -1; }
    function choose(it) {
      info[it.sku] = it;
      inp.value = it.sku; hid.value = it.new ? "" : it.sku;
      tr.dataset.chosen = window.ERPPrice.norm(it.sku);
      var d = tr.querySelector(".js-desc"); if (!d.value.trim()) d.value = it.name;
      var u = tr.querySelector(".js-uom"); if (!u.value.trim() || u.value === "PC") u.value = (it.unit === "pcs" || it.unit === "unit") ? "PC" : it.unit.toUpperCase();
      var q = tr.querySelector(".js-qty"); if (!q.value) q.value = 1;
      delete tr.dataset.stockManual;
      tr.querySelector(".js-stock").value = stockLabel(it, rowQty(tr));
      setHint(tr, it);
      close();
      if (SET.isPart(tr)) { recalc(); return; }      // komponen set: tanpa harga
      pricer.apply(tr, it.pl || null);
      recalc();
      tr.querySelector(".js-price").focus();
    }
    function render() {
      if (!items.length) { list.innerHTML = '<div class="ac-empty">' + t("Tidak ada di katalog — boleh diketik bebas") + '</div>'; list.hidden = false; return; }
      list.innerHTML = items.map(function (it, i) {
        return '<div class="ac-item' + (i === active ? " active" : "") + '" data-i="' + i + '" title="' + esc(it.name) + '"><span class="sku">' + esc(it.sku) +
          '</span><div class="meta stock-meta">' + stockHtml(it) + (it.note ? ' <span class="st-note" title="' + t("Catatan gudang") + '">⚠ ' + esc(it.note) + "</span>" : "") +
          (it.pl ? ' <span class="st-price">' + esc(window.ERPPrice.label(it.pl.p1, it.pl.cur)) + "</span>" : "") + '</div></div>';
      }).join("");
      list.hidden = false;
    }
    function search() {
      var q = inp.value.trim(), my = ++reqNo;
      if (q.length < 2) { close(); return; }
      fetch(searchUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (my !== reqNo) return; items = d.results || []; active = items.length ? 0 : -1; render(); });
    }
    inp.addEventListener("input", function () { hid.value = ""; clearTimeout(timer); timer = setTimeout(search, 200); });
    // Diketik lengkap tanpa memilih dari daftar → cari type persis agar P1 tetap terisi
    inp.addEventListener("change", function () {
      var key = window.ERPPrice.norm(inp.value);
      if (!key || key === tr.dataset.chosen) return;
      window.ERPPrice.exact(searchUrl, inp.value, function (it) {
        if (window.ERPPrice.norm(inp.value) !== key) return;
        if (it) choose(it); else { tr.dataset.chosen = key; setHint(tr, null); pricer.apply(tr, null); recalc(); }
      });
    });
    inp.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { active = Math.min(active + 1, items.length - 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(active - 1, 0); render(); e.preventDefault(); }
      else if (e.key === "Enter") { if (active >= 0 && items[active]) choose(items[active]); e.preventDefault(); }
      else if (e.key === "Escape") close();
    });
    list.addEventListener("mousedown", function (e) {
      var el = e.target.closest(".ac-item"); if (el) { e.preventDefault(); choose(items[parseInt(el.dataset.i, 10)]); }
    });
    inp.addEventListener("blur", function () { setTimeout(close, 150); });
    // STOCK diketik sendiri → tidak ditimpa label otomatis sampai barang/qty baris ini diganti
    tr.querySelector(".js-stock").addEventListener("input", function () { tr.dataset.stockManual = "1"; });
    tr.querySelector(".js-qty").addEventListener("change", function () {
      delete tr.dataset.stockManual;
      if (!SET.isPart(tr)) SET.parts(tbody, tr).forEach(function (p) { delete p.dataset.stockManual; });
      var it = info[hid.value]; if (it) tr.querySelector(".js-stock").value = stockLabel(it, rowQty(tr));
    });
    var rm = tr.querySelector(".js-remove");
    rm.addEventListener("click", function (e) {
      e.preventDefault();
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del) del.checked = true; else tr.remove();
      recalc();
    });
  }

  function newRow() {
    var idx = parseInt(totalForms.value, 10);
    var tmp = document.createElement("tbody");
    tmp.innerHTML = tmpl.replace(/__prefix__/g, idx).trim();
    var tr = tmp.firstElementChild;
    tbody.appendChild(tr); totalForms.value = idx + 1;
    tr.querySelector(".js-uom").value = "PC";
    bindRow(tr); pricer.init(tr);
    return tr;
  }
  document.getElementById("add-line").addEventListener("click", function (e) {
    e.preventDefault();
    newRow().querySelector(".js-type").focus(); recalc();
  });
  SET.bind({ tbody: tbody, add: newRow, change: recalc });

  // "Franco ..." mengikuti kota pelanggan
  var loc = document.getElementById("id_location"), price = document.getElementById("id_price_term");
  if (loc && price) {
    var lastLoc = loc.value.trim();
    loc.addEventListener("input", function () {
      var v = loc.value.trim().toUpperCase();
      var cur = price.value;
      if (/Franco \.\.\./.test(cur)) price.value = cur.replace("Franco ...", "Franco " + v);
      else if (lastLoc && cur.indexOf("Franco " + lastLoc.toUpperCase()) >= 0) price.value = cur.replace("Franco " + lastLoc.toUpperCase(), "Franco " + v);
      lastLoc = v;
    });
  }
  // Nama di surat & telp/email terisi dari data pelanggan bila kosong (dari teks pilihan)
  var cust = document.getElementById("id_customer"), cname = document.getElementById("id_customer_name");
  var custInfo = JSON.parse((document.getElementById("cust-info") || {}).textContent || "{}");
  function applyCustomer() {
    var c = custInfo[cust.value] || {};
    cname.value = c.name || "";
    [["id_phone", "phone"], ["id_email", "email"], ["id_attn", "attn"]].forEach(function (p) {
      var el = document.getElementById(p[0]); if (el) el.value = c[p[1]] || "";
    });
    // Syarat penawaran diingat per PT: ambil dari penawaran terakhir pelanggan ini
    if (c.terms) {
      Object.keys(c.terms).forEach(function (f) {
        var el = document.getElementById("id_" + f);
        if (el && f !== "location") el.value = c.terms[f];
      });
      var locEl = document.getElementById("id_location");
      if (locEl) {
        locEl.value = c.terms.location || "";
        if (c.terms.location) locEl.dispatchEvent(new Event("input"));
      }
    }
    // Angka hari di "Pembayaran" mengikuti termin pembayaran di data pelanggan
    var pay = document.getElementById("id_payment_term");
    if (pay && c.days && /\d+\s*hari/i.test(pay.value)) pay.value = pay.value.replace(/\d+(\s*hari)/i, c.days + "$1");
  }
  if (cust && cname) {
    cust.addEventListener("change", applyCustomer);
    // Penawaran BARU yang dibuka dengan pelanggan sudah terpilih → langsung pakai ingatan PT itu (edit tidak ditimpa)
    if (ed.dataset.new === "1" && cust.value) applyCustomer();
  }

  // Kode sales diubah → akhiran nomor otomatis ikut (selama nomor belum diketik manual)
  var numEl = document.getElementById("id_number"), numAuto = document.getElementById("id_number_auto"),
      code = document.getElementById("id_sales_code");
  if (numEl && numAuto && code) code.addEventListener("input", function () {
    if (numEl.value !== numAuto.value) return;
    var base = numAuto.value.split("/").slice(0, 4).join("/");
    var c = code.value.trim().toUpperCase();
    numEl.value = numAuto.value = c ? base + "/" + c : base;
  });

  tbody.querySelectorAll("tr.line").forEach(bindRow);
  tbody.querySelectorAll("tr.line").forEach(function (tr) {
    if (tr.querySelector(".js-stock").value.trim()) tr.dataset.stockManual = "1";   // STOCK tersimpan dihormati
    var inp = tr.querySelector(".js-type");
    if (!inp || !inp.value.trim()) return;
    window.ERPPrice.exact(searchUrl, inp.value, function (it) { if (it) { info[it.sku] = it; setHint(tr, it); } });
  });
  ed.addEventListener("input", recalc);
  recalc();
})();
