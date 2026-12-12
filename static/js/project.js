// Editor penawaran project: material + jasa, @Price = harga dasar × kurs × FP, rekap + SF + harga dicetak.
(function () {
  "use strict";
  var ed = document.getElementById("q-editor");
  if (!ed) return;
  var P = window.ERPPrice;
  var searchUrl = ed.dataset.searchUrl, step = ed.dataset.step || 5;
  var whCodes = JSON.parse((document.getElementById("wh-codes") || {}).textContent || "{}");
  var totalForms = document.getElementById("id_lines-TOTAL_FORMS");
  var $ = function (id) { return document.getElementById(id); };
  var rateEl = $("id_eur_rate"), lvlEl = $("id_price_level"), minusEl = $("id_price_minus"), upEl = $("id_price_up");
  var sfEl = $("id_sf_percent"), roundEl = $("id_round_to");
  var panelForms = $("id_panels-TOTAL_FORMS"), blocksEl = $("panel-blocks"), formEl = $("q-form");
  var num = P.num.bind(P);
  function fmt(n) { return (n).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function esc(t) { var d = document.createElement("div"); d.textContent = t == null ? "" : String(t); return d.innerHTML; }

  function rowFactor(tr) {
    var lvl = tr.querySelector(".js-lvl").value;
    if (lvl === "0") return num(tr.querySelector(".js-factor").value);
    return P.levelFactor(lvl || lvlEl.value || 1, minusEl.value, step, upEl.value);
  }

  // Multi-panel (v1.10.109): tiap .panel-block = satu panel (formset "panels") dengan material, jasa & harganya
  var SET = window.ERPSet;
  function matBodyOf(block) { return block.querySelector(".mat-lines tbody"); }
  function panelIndex(block) { var m = /panels-(\d+)-/.exec(block.querySelector(".js-panel-name").name); return m ? m[1] : "0"; }
  function panelAlive(block) { return !block.querySelector("input[name^='panels-'][name$='-DELETE']").checked; }
  function liveBlocks() { return Array.prototype.filter.call(blocksEl.querySelectorAll(".panel-block"), panelAlive); }
  function priceRow(tr) {
    if (SET.isPart(tr)) return 0;      // komponen set (v1.10.56): harga ikut baris set
    var lvl = tr.querySelector(".js-lvl").value, x = tr.querySelector(".js-fp-x");
    x.hidden = lvl !== "0";
    var f = rowFactor(tr), base = tr.querySelector(".js-p1").value, price = tr.querySelector(".js-price");
    tr.querySelector(".js-fp-text").textContent = lvl === "0" ? "" :
      (lvl ? "" : "default · ") + "× " + f.toLocaleString("en-SG", { maximumFractionDigits: 4 });
    var curEl = tr.querySelector(".js-cur"), secEl = tr.querySelector(".js-section");
    // Biaya dasar jasa selalu dalam mata uang dokumen; material tanpa harga dasar ikut mata uang dokumen
    if ((secEl && secEl.value === "service") || String(base).trim() === "") curEl.value = window.ERPCur.code();
    if (String(base).trim() !== "") {
      var cur = curEl.value || "SGD";
      price.value = (Math.round((num(base) * window.ERPCur.fx(cur, rateEl.value) * f) * 100) / 100);
      price.readOnly = true;
    } else price.readOnly = false;
    price.classList.toggle("calc", price.readOnly);
    tr.querySelector(".js-price-text").textContent = price.readOnly ? fmt(num(price.value)) : "";
    tr.querySelector(".js-price-text").title = window.t("Dihitung dari harga dasar × FP");
    var t = (Math.round((num(tr.querySelector(".js-qty").value) * num(price.value)) * 100) / 100);
    tr.querySelector(".js-line-total").textContent = fmt(t);
    return t;
  }

  function suggest(v) {
    var r = num(roundEl.value) || 1, s = v * (1 + num(sfEl.value) / 100);
    return s > 0 ? Math.ceil(s / r - 1e-9) * r : 0;
  }

  function recalcBlock(block, sf) {
    var sums = { material: 0, service: 0 }, idx = panelIndex(block), body = matBodyOf(block);
    block.querySelectorAll("tr.line").forEach(function (tr) {
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del && del.checked) { tr.style.display = "none"; return; }
      tr.querySelector(".js-panel").value = idx;
      sums[tr.dataset.sec] += priceRow(tr);
    });
    body.querySelectorAll("tr.set-part").forEach(function (tr) {     // label stok komponen dari qty total
      var it = tr._item; if (it) tr.querySelector(".js-stock").value = stockLabel(it, num(tr.querySelector(".js-qty").value) * SET.setQty(body, tr));
    });
    SET.refresh(body);
    var put = function (cls, v) { block.querySelector(cls).textContent = fmt(v); };
    put(".mat-sum", sums.material); put(".sum-mat", sums.material); put(".sf-mat", sums.material * sf);
    put(".svc-sum", sums.service); put(".sum-svc", sums.service); put(".sf-svc", sums.service * sf);
    put(".sum-panel", sums.material + sums.service); put(".sf-panel", (sums.material + sums.service) * sf);
    var printed = 0;
    [[".js-mat-price", sums.material], [".js-svc-price", sums.service]].forEach(function (p) {
      var el = block.querySelector(p[0]);
      // kolom yang sedang diketik tidak ditimpa usulan (dikosongkan → terisi lagi saat ditinggal)
      if (el.dataset.locked !== "1" && el !== document.activeElement) el.value = suggest(p[1]);
      el.classList.toggle("locked", el.dataset.locked === "1");
      el.title = el.dataset.locked === "1" ? tf("Diketik manual (usulan: {0})", fmt(suggest(p[1]))) : t("Usulan otomatis");
      printed += num(el.value);
    });
    put(".print-panel", printed);
    var name = block.querySelector(".js-panel-name").value.trim();
    block.querySelector(".js-panel-label").textContent = name || "panel";
    sums.printed = printed;
    return sums;
  }

  function recalc() {
    var sf = 1 + num(sfEl.value) / 100, all = 0, printedAll = 0, per = [];
    var live = liveBlocks();
    blocksEl.querySelectorAll(".panel-block").forEach(function (block) {
      block.hidden = !panelAlive(block);
      if (block.hidden) return;
      var s = recalcBlock(block, sf);
      all += s.material + s.service; printedAll += s.printed;
      per.push(s);
    });
    formEl.classList.toggle("multi-panel", live.length > 1);
    $("sum-all").textContent = fmt(all);
    $("sf-all").textContent = fmt(all * sf);
    $("print-all").textContent = fmt(printedAll);
    return per;
  }

  // Label STOCK (dicetak): READY bila ada stok gudang cukup, selain itu INDENT
  function stockLabel(it, qty) {
    var ok = Object.keys(it.stock || {}).some(function (wid) {
      var w = whCodes[wid];     // stok bebas = stok − booking − jatah pesanan indent belum dikirim (v1.10.58)
      return w && num(it.stock[wid]) - num((it.booked || {})[wid]) - num((it.indent || {})[wid]) >= (qty || 1);
    });
    return ok ? "READY" : "INDENT";
  }

  function bindAuto(tr) {
    var inp = tr.querySelector(".js-type");
    if (!inp) return;
    var list = tr.querySelector(".ac-list"), hid = tr.querySelector(".js-qp");
    var timer = null, items = [], active = -1, reqNo = 0;
    function close() { list.hidden = true; active = -1; }
    function choose(it) {
      inp.value = it.sku; hid.value = it.new ? "" : it.sku;
      tr.dataset.chosen = P.norm(it.sku);
      var d = tr.querySelector(".js-desc"); if (!d.value.trim()) d.value = it.name;
      var q = tr.querySelector(".js-qty"); if (!q.value) q.value = 1;
      var b = tr.querySelector(".js-brand"); if (b && !b.value.trim()) b.value = "SIEMENS";
      tr.querySelector(".js-stock").value = stockLabel(it, num(q.value));
      tr._item = it;
      if (it.pl && !SET.isPart(tr)) {
        tr.querySelector(".js-cur").value = it.pl.cur || "SGD";
        tr.querySelector(".js-p1").value = it.pl.p1;
      }
      close(); recalc();
    }
    function render() {
      if (!items.length) { list.innerHTML = '<div class="ac-empty">' + t("Tidak ada di katalog — boleh diketik bebas") + '</div>'; list.hidden = false; return; }
      list.innerHTML = items.map(function (it, i) {
        return '<div class="ac-item' + (i === active ? " active" : "") + '" data-i="' + i + '" title="' + esc(it.name) + '"><span class="sku">' +
          esc(it.sku) + '</span><div class="meta">' + esc(it.name).slice(0, 80) +
          (it.pl ? ' · <span class="st-price">' + esc(P.label(it.pl.p1, it.pl.cur)) + "</span>" : "") + "</div></div>";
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
    inp.addEventListener("change", function () {
      var key = P.norm(inp.value);
      if (!key || key === tr.dataset.chosen) return;
      P.exact(searchUrl, inp.value, function (it) { if (it && P.norm(inp.value) === key) choose(it); });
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
  }

  function bindRow(tr) {
    bindAuto(tr);
    tr.querySelector(".js-remove").addEventListener("click", function (e) {
      e.preventDefault();
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del) del.checked = true; else tr.remove();
      recalc();
    });
  }

  function newRow(block, sec) {
    var idx = parseInt(totalForms.value, 10);
    var tmp = document.createElement("tbody");
    tmp.innerHTML = $("tpl-" + sec).innerHTML.replace(/__prefix__/g, idx).trim();
    var tr = tmp.firstElementChild;
    block.querySelector(sec === "material" ? ".mat-lines tbody" : ".svc-lines tbody").appendChild(tr);
    tr.querySelector(".js-panel").value = panelIndex(block);
    totalForms.value = idx + 1;
    tr.querySelector(".js-section").value = sec;
    tr.querySelector(".js-qty").value = 1;
    if (sec === "material") { tr.querySelector(".js-uom").value = "PC"; tr.querySelector(".js-cur").value = window.ERPCur.code(); }
    else {
      tr.querySelector(".js-uom").value = "LOT"; tr.querySelector(".js-cur").value = window.ERPCur.code();
      tr.querySelector(".js-lvl").value = "0"; tr.querySelector(".js-factor").value = "1";
    }
    bindRow(tr);
    return tr;
  }
  ed.addEventListener("click", function (e) {
    var btn = e.target.closest(".js-add");
    if (!btn) return;
    e.preventDefault();
    var tr = newRow(btn.closest(".panel-block"), btn.dataset.sec);
    recalc();
    (tr.querySelector(".js-type") || tr.querySelector(".js-desc")).focus();
  });

  // Harga dicetak: terkunci bila diketik sendiri (atau tersimpan beda dari usulan); "pakai usulan lagi" membuka kunci
  function priceEls(block) { return [block.querySelector(".js-mat-price"), block.querySelector(".js-svc-price")]; }
  function bindBlock(block) {
    SET.bind({ tbody: matBodyOf(block), add: function () { return newRow(block, "material"); }, change: recalc });
    priceEls(block).forEach(function (el) {
      el.dataset.locked = el.value.trim() === "" ? "" : "1";
      el.addEventListener("input", function () { el.dataset.locked = el.value.trim() === "" ? "" : "1"; });
      el.addEventListener("blur", recalc);
    });
    block.querySelector(".js-panel-remove").addEventListener("click", function () {
      if (liveBlocks().length < 2) return;
      var label = block.querySelector(".js-panel-name").value.trim();
      if (!window.confirm(label ? tf("Hapus panel {0} beserta semua material dan jasanya?", label) : t("Hapus panel ini beserta semua material dan jasanya?"))) return;
      block.querySelector("input[name^='panels-'][name$='-DELETE']").checked = true;
      block.querySelectorAll("tr.line input[name$='-DELETE']").forEach(function (del) { del.checked = true; });
      recalc();
    });
  }
  blocksEl.querySelectorAll(".panel-block").forEach(bindBlock);
  var firstSums = recalc();
  liveBlocks().forEach(function (block, i) {
    var els = priceEls(block), s = firstSums[i];
    [[els[0], s.material], [els[1], s.service]].forEach(function (p) {
      if ((Math.round((num(p[0].value)) * 100) / 100) === suggest(p[1])) p[0].dataset.locked = "";
    });
  });
  document.querySelector(".js-reprice").addEventListener("click", function () {
    liveBlocks().forEach(function (block) { priceEls(block).forEach(function (el) { el.dataset.locked = ""; }); });
    recalc();
  });

  ed.querySelector(".js-add-panel").addEventListener("click", function () {
    var n = parseInt(panelForms.value, 10), holder = document.createElement("div");
    holder.innerHTML = $("tpl-panel").innerHTML.replace(/__prefix__/g, n).trim();
    var block = holder.firstElementChild;
    blocksEl.appendChild(block);
    panelForms.value = n + 1;
    bindBlock(block);
    newRow(block, "material"); newRow(block, "service");
    recalc();
    block.querySelector(".js-panel-name").focus();
  });

  // Data pelanggan → nama di surat, attn, telp, email
  var cust = $("id_customer"), cname = $("id_customer_name");
  var custInfo = JSON.parse(($("cust-info") || {}).textContent || "{}");
  if (cust && cname) cust.addEventListener("change", function () {
    var c = custInfo[cust.value] || {};
    cname.value = c.name || "";
    [["id_phone", "phone"], ["id_email", "email"], ["id_attn", "attn"]].forEach(function (p) {
      var el = $(p[0]); if (el) el.value = c[p[1]] || "";
    });
    var loc = $("id_location"); if (loc) loc.value = (c.terms && c.terms.location) || c.city || "";
  });

  // Kode sales diubah → akhiran nomor otomatis ikut (selama nomor belum diketik manual)
  var numEl = $("id_number"), numAuto = $("id_number_auto"), code = $("id_sales_code");
  if (numEl && numAuto && code) code.addEventListener("input", function () {
    if (numEl.value !== numAuto.value) return;
    var base = numAuto.value.split("/").slice(0, 4).join("/"), c = code.value.trim().toUpperCase();
    numEl.value = numAuto.value = c ? base + "/" + c : base;
  });

  ed.querySelectorAll("tr.line").forEach(bindRow);
  window.ERPCur.watch(recalc);        // pelanggan lokal ↔ overseas: harga dasar dikonversi ke mata uang dokumen
  ed.addEventListener("input", recalc);
  ed.addEventListener("change", recalc);
  [sfEl, roundEl].forEach(function (el) { el.addEventListener("input", recalc); el.addEventListener("change", recalc); });
  recalc();
})();
