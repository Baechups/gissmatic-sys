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
  // Harga jual = harga dasar (price list) → mata uang penawaran ÷ (1 − margin%) × (1 − diskon tambahan%).
  // Baris "auto" (Unit price tidak diketik) dihitung ulang tiap margin / mata uang / kurs berubah.
  var rateEl = document.getElementById("id_eur_rate"), marginEl = document.getElementById("id_margin_percent"),
      discEl = document.getElementById("id_discount_percent");
  function autoPrice(tr) {
    var p1 = num(tr.querySelector("input[name$='-list_price']").value);
    if (!p1) return null;
    var cur = tr.querySelector("input[name$='-list_currency']").value || "SGD";
    var m = num(marginEl && marginEl.value), d = num(discEl && discEl.value);
    if (m >= 100) return null;
    var v = p1 * window.ERPCur.fx(cur, rateEl ? rateEl.value : 0) / (1 - m / 100) * (1 - d / 100);
    return v > 0 ? Math.round(v * 100 + 1e-7) / 100 : null;
  }
  function baseLabel(tr) {
    var el = tr.querySelector(".js-base"); if (!el) return;
    var p1 = num(tr.querySelector("input[name$='-list_price']").value);
    var cur = tr.querySelector("input[name$='-list_currency']").value || "SGD";
    el.textContent = p1 ? "List " + cur + " " + fmt(p1) + (tr.dataset.manual ? " · price typed manually" : "") : "";
  }
  function repriceRow(tr) {
    if (SET.isPart(tr)) return;
    var inp = tr.querySelector(".js-price");
    if (!tr.dataset.manual) {
      var v = autoPrice(tr);
      inp.value = v == null ? "" : v.toFixed(2);
      inp.classList.toggle("is-auto", v != null);
      inp.placeholder = num(tr.querySelector("input[name$='-list_price']").value) ? "auto" : "on request";
    } else inp.classList.remove("is-auto");
    baseLabel(tr);
  }
  function reprice() { tbody.querySelectorAll("tr.line").forEach(repriceRow); recalc(); }
  function setBase(tr, pl) {
    tr.querySelector("input[name$='-list_price']").value = pl && pl.p1 ? pl.p1 : "";
    tr.querySelector("input[name$='-list_currency']").value = pl && pl.p1 ? (pl.cur || "SGD") : "";
    delete tr.dataset.manual;
    repriceRow(tr);
  }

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
    return best ? "Ex-stock" : "Indent";
  }

  // Rincian stok per gudang untuk marketing (TIDAK dicetak di penawaran)
  var whOrder = Object.keys(whCodes).sort(function (a, b) {
    var x = whCodes[a], y = whCodes[b];
    return x.code === y.code ? 0 : (x.code < y.code ? -1 : 1);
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
    var n = 0, units = 0, pos = 0;
    tbody.querySelectorAll("tr.line").forEach(function (tr) {
      if (tr.style.display === "none") return;
      var p = tr.querySelector(".js-pos");
      if (SET.isPart(tr)) { if (p) p.textContent = ""; return; }
      pos += 1; if (p) p.textContent = pos;
      if (tr.querySelector(".js-type").value.trim()) { n += 1; units += num(tr.querySelector(".js-qty").value); }
    });
    var ship = shipEl ? (Math.round((num(shipEl.value)) * 100) / 100) : 0;
    var gstOn = !!document.querySelector("#qd-location input[value='1']:checked");
    var rate = num(ed.dataset.tax), taxName = ed.dataset.taxName || "GST";
    var sub = Math.round((tot + ship) * 100) / 100, tax = gstOn ? Math.round(sub * rate + 1e-7) / 100 : 0;
    var code = window.ERPCur.code();
    document.getElementById("q-sub").textContent = code + " " + fmt(sub);
    document.getElementById("q-tax-label").textContent = taxName + " " + rate + "%";
    document.getElementById("q-tax").textContent = code + " " + fmt(tax);
    document.getElementById("q-tax-row").style.display = gstOn ? "" : "none";
    document.getElementById("q-total").textContent = code + " " + fmt(sub + tax);
    var m = num(marginEl && marginEl.value);
    document.getElementById("q-summary").innerHTML = "<b>" + n + "</b> lines · <b>" + fmtQty(units) + "</b> units · " + code +
      (gstOn ? " + " + rate + "% " + esc(taxName) : " · no " + esc(taxName)) + " · margin <b>" + m + "%</b>";
    document.querySelectorAll("#qd-location .qd-seg-opt").forEach(function (l) { l.classList.toggle("on", l.querySelector("input").checked); });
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
      if (tr._syncDesc) tr._syncDesc();
      var u = tr.querySelector(".js-uom"); if (!u.value.trim() || u.value === "PC") u.value = (it.unit === "pcs" || it.unit === "unit") ? "PC" : it.unit.toUpperCase();
      var q = tr.querySelector(".js-qty"); if (!q.value) q.value = 1;
      delete tr.dataset.stockManual;
      tr.querySelector(".js-stock").value = stockLabel(it, rowQty(tr));
      setHint(tr, it);
      close();
      if (SET.isPart(tr)) { recalc(); return; }      // komponen set: tanpa harga
      setBase(tr, it.pl || null);
      recalc();
      tr.querySelector(".js-qty").focus();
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
        if (it) choose(it); else { tr.dataset.chosen = key; setHint(tr, null); setBase(tr, null); recalc(); }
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
    // Deskripsi: ringkas (2 baris, abu-abu) — klik ringkasan / "Edit description" untuk membuka kotak isian
    var descEl = tr.querySelector(".js-desc"), descBtn = tr.querySelector(".js-desc-toggle");
    var prev = document.createElement("div"); prev.className = "qd-desc-preview"; prev.title = "Click to edit";
    descEl.insertAdjacentElement("afterend", prev);
    function syncDesc() {
      var open = tr.dataset.descOpen === "1", txt = descEl.value.trim();
      tr.classList.toggle("has-desc", open);
      prev.textContent = open ? "" : txt;
      if (descBtn) descBtn.textContent = open ? "Done" : (txt ? "Edit description" : "+ Description");
    }
    function toggleDesc() {
      tr.dataset.descOpen = tr.dataset.descOpen === "1" ? "0" : "1"; syncDesc();
      if (tr.dataset.descOpen === "1") descEl.focus();
    }
    if (descBtn) descBtn.addEventListener("click", toggleDesc);
    prev.addEventListener("click", toggleDesc);
    descEl.addEventListener("input", syncDesc);
    tr._syncDesc = syncDesc; syncDesc();
    // Unit price diketik → manual; dikosongkan → kembali dihitung dari price list
    tr.querySelector(".js-price").addEventListener("input", function () {
      if (this.value.trim() === "") delete tr.dataset.manual; else tr.dataset.manual = "1";
      this.classList.remove("is-auto"); baseLabel(tr);
    });
    tr.querySelector(".js-price").addEventListener("change", function () { if (!tr.dataset.manual) { repriceRow(tr); recalc(); } });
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
    bindRow(tr); repriceRow(tr);
    return tr;
  }
  document.getElementById("add-line").addEventListener("click", function (e) {
    e.preventDefault();
    newRow().querySelector(".js-type").focus(); recalc();
  });
  SET.bind({ tbody: tbody, add: newRow, change: recalc });

  // Pelanggan tersimpan dipilih → isi nama, alamat, kontak
  var cust = document.getElementById("id_customer"), cname = document.getElementById("id_customer_name");
  var custInfo = JSON.parse((document.getElementById("cust-info") || {}).textContent || "{}");
  function applyCustomer() {
    var c = custInfo[cust.value] || {};
    cname.value = c.name || "";
    [["id_phone", "phone"], ["id_email", "email"], ["id_attn", "attn"], ["id_address", "address"]].forEach(function (p) {
      var el = document.getElementById(p[0]); if (el) el.value = c[p[1]] || "";
    });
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

  // Baris tersimpan: harga sama dengan hitungan otomatis (atau kosong) = auto, selain itu = diketik manual
  tbody.querySelectorAll("tr.line").forEach(function (tr) {
    var inp = tr.querySelector(".js-price"), a = autoPrice(tr);
    if (inp.value.trim() !== "" && !(a != null && Math.abs(a - num(inp.value)) < 0.006)) tr.dataset.manual = "1";
  });
  tbody.querySelectorAll("tr.line").forEach(bindRow);
  tbody.querySelectorAll("tr.line").forEach(repriceRow);
  [rateEl, document.getElementById("id_usd_rate"), marginEl, discEl].forEach(function (el) {
    if (el) el.addEventListener("input", reprice);
  });
  document.querySelectorAll("#qd-location input").forEach(function (r) { r.addEventListener("change", recalc); });
  window.ERPCur.watch(reprice);

  // Clear all lines / paste list
  var clearBtn = document.getElementById("clear-lines");
  if (clearBtn) clearBtn.addEventListener("click", function () {
    if (!window.confirm("Clear all lines?")) return;
    tbody.querySelectorAll("tr.line").forEach(function (tr) {
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del) { del.checked = true; tr.style.display = "none"; } else tr.remove();
    });
    newRow(); recalc();
  });
  function emptyRow() {
    var out = null;
    tbody.querySelectorAll("tr.line").forEach(function (tr) {
      if (!out && tr.style.display !== "none" && !tr.querySelector(".js-type").value.trim()) out = tr;
    });
    return out || newRow();
  }
  var pasteBtn = document.getElementById("paste-add");
  if (pasteBtn) pasteBtn.addEventListener("click", function () {
    var box = document.getElementById("paste-box");
    box.value.split(/\r?\n/).forEach(function (line) {
      var parts = line.split(/\t|;|,|\s{2,}|\s+(?=\d+(?:[.,]\d+)?\s*(?:pcs?|pc|ea|unit|nos)?\s*$)/i).map(function (x) { return x.trim(); }).filter(Boolean);
      if (!parts.length) return;
      var qty = 1;
      for (var i = 1; i < parts.length; i++) { var m = /^(\d+(?:[.,]\d+)?)\s*(?:pcs?|pc|ea|unit|nos)?$/i.exec(parts[i]); if (m) { qty = num(m[1]) || 1; break; } }
      var tr = emptyRow(), inp = tr.querySelector(".js-type");
      inp.value = parts[0]; tr.querySelector(".js-qty").value = qty;
      inp.dispatchEvent(new Event("change"));
    });
    box.value = ""; recalc();
  });

  // Requests: buka draft / penawaran yang dipilih
  var reqSel = document.getElementById("qd-requests");
  if (reqSel) reqSel.addEventListener("change", function () { if (reqSel.value) window.location.href = reqSel.value; });

  // Save as defaults (kurs)
  var saveRates = document.getElementById("save-rates");
  if (saveRates) saveRates.addEventListener("click", function () {
    var msg = document.getElementById("save-rates-msg"), fd = new FormData();
    fd.append("eur_rate", rateEl.value); fd.append("usd_rate", document.getElementById("id_usd_rate").value);
    fd.append("csrfmiddlewaretoken", document.querySelector("#q-form input[name=csrfmiddlewaretoken]").value);
    fetch(saveRates.dataset.url, { method: "POST", body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (d) { msg.textContent = d.ok ? "Saved" : (d.error || "Not saved"); })
      .catch(function () { msg.textContent = "Not saved"; });
  });
  tbody.querySelectorAll("tr.line").forEach(function (tr) {
    if (tr.querySelector(".js-stock").value.trim()) tr.dataset.stockManual = "1";   // STOCK tersimpan dihormati
    var inp = tr.querySelector(".js-type");
    if (!inp || !inp.value.trim()) return;
    window.ERPPrice.exact(searchUrl, inp.value, function (it) { if (it) { info[it.sku] = it; setHint(tr, it); } });
  });
  ed.addEventListener("input", recalc);
  recalc();
})();
