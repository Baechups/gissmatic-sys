// Form Transaksi Project (v1.10.19): baris material (BOQ) + jasa, nilai sesuai PO, termin pembayaran.
// Hitungan di sini hanya pratinjau — server menghitung ulang harga per baris, DPP & GST tiap termin.
(function () {
  var form = document.getElementById("ptx-form");
  if (!form) return;
  var editor = document.getElementById("ptx-editor");
  var searchUrl = editor.dataset.searchUrl;
  function data(id) { var el = document.getElementById(id); try { return el ? JSON.parse(el.textContent) : null; } catch (e) { return null; } }
  var LINES = data("ptx-lines-data") || [], TERMS = data("ptx-terms-data") || [], PRESETS = data("ptx-presets") || {}, BASES = data("ptx-bases") || [];
  var matBody = document.getElementById("mat-lines"), svcBody = document.getElementById("svc-lines"), termBody = document.getElementById("term-lines");
  function $(id) { return document.getElementById(id); }
  function num(v) { var x = parseFloat(String(v == null ? "" : v).replace(",", ".")); return isNaN(x) ? 0 : x; }
  function rp(n) { return (n).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function el(html) { var t = document.createElement("tbody"); t.innerHTML = html.trim(); return t.firstChild; }
  function setVals(tr, vals) { Object.keys(vals).forEach(function (k) { var i = tr.querySelector("[name='" + k + "']"); if (i && vals[k] != null) i.value = vals[k]; }); }
  var DEL = '<td><button class="btn btn-sm btn-danger js-del" type="button" title="' + t("Hapus baris") + '">✕</button></td>';

  // Barang 1 set (v1.10.56): baris komponen (m_set=1) = barang katalog milik baris material di atasnya; qty = per set,
  // harga & brand ikut baris set (harga komponen 0), stok & Ready/Indent sendiri
  function matRow(v) {
    var tr = el('<tr class="line"><td class="js-no"></td>' +
      '<td><input type="hidden" name="m_set" value=""><div class="ac"><input class="input" name="m_code" autocomplete="off" spellcheck="false" placeholder="SKU / type"><div class="ac-list" hidden></div></div><div class="muted js-hint" style="font-size:.75rem;margin-top:.2rem"></div>' +
      '<button class="btn btn-sm set-add js-set-add" type="button" title="' + t("Tambah komponen (barang 1 set)") + '">' + t("+ Komponen") + '</button></td>' +
      '<td><textarea class="input" name="m_name" rows="1" placeholder="' + t("Deskripsi") + '"></textarea></td>' +
      '<td><input class="input num" name="m_qty" type="number" step="any" min="0" value="1">' +
      '<div class="supply-pick"><select class="input js-supply" name="m_supply" title="Ready stock / Indent"><option value="">' + t("Otomatis") + '</option>' +
      '<option value="ready">Ready stock</option><option value="indent">Indent</option></select></div></td>' +
      '<td><input class="input" name="m_unit" list="ptx-units" placeholder="PCS"></td>' +
      '<td><input class="input" name="m_brand" placeholder="Brand"></td>' +
      '<td><input class="input num" name="m_price" type="number" step="any" min="0" placeholder="0"></td>' +
      '<td class="num js-total">0</td>' + DEL + '</tr>');
    if (v) setVals(tr, {m_code: v.code, m_name: v.name, m_qty: v.qty, m_unit: v.unit, m_brand: v.brand, m_price: v.price, m_supply: v.supply});
    if (v && v.set) makePart(tr);
    var sup = tr.querySelector("[name='m_supply']");     // Ready / Indent (v1.10.50), indent diberi warna
    function tint() { sup.classList.toggle("is-indent", sup.value === "indent"); }
    sup.addEventListener("change", tint); tint();
    bindAc(tr);
    return tr;
  }
  function makePart(tr) {
    tr.classList.add("set-part");
    tr.querySelector("[name='m_set']").value = "1";
    tr.querySelector(".js-set-add").remove();
    tr.querySelector("[name='m_qty']").title = "Qty per 1 set";
    ["m_brand", "m_price"].forEach(function (n) { var i = tr.querySelector("[name='" + n + "']"); i.value = ""; i.hidden = true; });
    tr.querySelector("[name='m_price']").insertAdjacentHTML("afterend", '<span class="muted set-note">' + t("ikut set") + '</span>');
  }
  function partsOf(tr) {         // baris komponen tepat di bawah baris set
    var out = [], n = tr.nextElementSibling;
    while (n && n.classList.contains("set-part")) { out.push(n); n = n.nextElementSibling; }
    return out;
  }
  function svcRow(v) {
    var tr = el('<tr class="line"><td class="js-no"></td>' +
      '<td><textarea class="input" name="s_name" rows="1" placeholder="' + t("Mis.") + ' Programming PLC &amp; HMI"></textarea></td>' +
      '<td><input class="input num" name="s_qty" type="number" step="any" min="0" value="1"></td>' +
      '<td><input class="input" name="s_unit" list="ptx-units" placeholder="LOT"></td>' +
      '<td><input class="input num" name="s_price" type="number" step="any" min="0" placeholder="0"></td>' +
      '<td class="num js-total">0</td>' + DEL + '</tr>');
    if (v) setVals(tr, {s_name: v.name, s_qty: v.qty, s_unit: v.unit, s_price: v.price});
    return tr;
  }
  function termRow(v) {
    var opts = BASES.map(function (b) { return '<option value="' + b[0] + '">' + t(b[1]) + "</option>"; }).join("");
    var tr = el('<tr class="line"><td><input class="input" name="t_label" placeholder="' + t("Mis.") + ' Material 90%"></td>' +
      '<td><select class="input" name="t_basis">' + opts + "</select></td>" +
      '<td><input class="input num" name="t_pct" type="number" step="any" min="0" max="100"></td>' +
      '<td class="num js-dpp">0</td>' +
      '<td><input class="input" name="t_cond" placeholder="' + t("Mis.") + ' Material diterima / Setelah BAST"></td>' +
      '<td><input class="input num" name="t_days" type="number" min="0" value="30"></td>' + DEL + "</tr>");
    if (v) setVals(tr, {t_label: v.label, t_basis: v.basis, t_pct: v.percent, t_cond: v.condition, t_days: v.due_days});
    return tr;
  }

  function lineTotal(tr, p) { if (tr.classList.contains("set-part")) return 0; return num(tr.querySelector("[name='" + p + "_qty']").value) * num(tr.querySelector("[name='" + p + "_price']").value); }
  function recalc() {
    var mat = 0, svc = 0;
    [[matBody, "m"], [svcBody, "s"]].forEach(function (x) {
      var no = 0, setQty = 0;
      x[0].querySelectorAll("tr.line").forEach(function (tr) {
        var t = lineTotal(tr, x[1]), part = tr.classList.contains("set-part");
        if (!part) setQty = num(tr.querySelector("[name='" + x[1] + "_qty']").value);
        tr.querySelector(".js-no").textContent = part ? "" : ++no;
        var sn = tr.querySelector(".set-note");
        if (sn) sn.textContent = "× " + rp(setQty) + " set = " + rp(setQty * num(tr.querySelector("[name='m_qty']").value));
        tr.querySelector(".js-total").textContent = rp(t);
        if (x[1] === "m") mat += t; else svc += t;
      });
    });
    $("mat-sum").textContent = rp(mat); $("svc-sum").textContent = rp(svc);
    $("calc-mat").textContent = rp(mat); $("calc-svc").textContent = rp(svc);
    var mv = $("id_material_value").value.trim() === "" ? mat : num($("id_material_value").value);
    var sv = $("id_service_value").value.trim() === "" ? svc : num($("id_service_value").value);
    var dpp = mv + sv, taxOn = $("id_tax_enabled").checked, rate = num($("id_tax_rate").value);
    var tax = taxOn ? (Math.round((dpp * rate / 100) * 100) / 100) : 0;
    $("v-dpp").textContent = rp(dpp); $("v-tax").textContent = taxOn ? rp(tax) : "–"; $("v-total").textContent = rp(dpp + tax);
    $("id_tax_rate").disabled = !taxOn;
    var base = {material: mv, service: sv, total: dpp}, pct = {}, sum = 0;
    termBody.querySelectorAll("tr.line").forEach(function (tr) {
      var b = tr.querySelector("[name='t_basis']").value, p = num(tr.querySelector("[name='t_pct']").value);
      var d = (Math.round(((base[b] || 0) * p / 100) * 100) / 100);
      tr.querySelector(".js-dpp").textContent = rp(d);
      pct[b] = (pct[b] || 0) + p; sum += d;
    });
    $("term-sum").textContent = rp(sum);
    var names = {material: "Material", service: t("Jasa"), total: "Total"}, parts = [], ok = true;
    Object.keys(pct).forEach(function (b) { if (Math.abs(pct[b] - 100) > 0.001) ok = false; parts.push(names[b] + " " + (Math.round(pct[b] * 100) / 100) + "%"); });
    if (pct.total && (pct.material || pct.service)) ok = false;
    if (!pct.total && ((mv > 0 && !pct.material) || (sv > 0 && !pct.service))) ok = false;
    $("term-check").innerHTML = parts.length ? '<span class="badge ' + (ok ? "b-ok" : "b-warn") + '"></span>' : "";
    if (parts.length) $("term-check").firstChild.textContent = parts.join(" · ") + (ok ? "" : " — " + t("periksa"));
  }

  // ------------------------------------------------------------ autocomplete SKU material
  function bindAc(tr) {
    var inp = tr.querySelector("[name='m_code']"), list = tr.querySelector(".ac-list"), hint = tr.querySelector(".js-hint");
    var items = [], active = -1, timer = null, reqNo = 0;
    function wh() { var s = $("id_warehouse"); return s ? s.value : ""; }
    function whName() { var s = $("id_warehouse"); return s && s.selectedIndex >= 0 ? s.options[s.selectedIndex].text : t("gudang"); }
    function close() { list.hidden = true; active = -1; }
    function render() {
      if (!items.length) { close(); return; }
      list.innerHTML = "";
      items.forEach(function (it, i) {
        var d = document.createElement("div");
        d.className = "ac-item" + (i === active ? " active" : "");
        var s = document.createElement("span"); s.className = "sku"; s.textContent = it.sku;
        var m = document.createElement("div"); m.className = "meta";
        m.textContent = (it.new ? t("Belum di katalog (price list)") : tf("Stok {0}: {1} {2}", whName(), num((it.stock || {})[wh()]).toLocaleString("en-SG"), it.unit || "")) + " · " + (it.name || "");
        d.appendChild(s); d.appendChild(m);
        d.addEventListener("mousedown", function (e) { e.preventDefault(); choose(it); });
        list.appendChild(d);
      });
      list.hidden = false;
    }
    function choose(it) {
      inp.value = it.sku;
      var name = tr.querySelector("[name='m_name']"), unit = tr.querySelector("[name='m_unit']");
      if (!name.value.trim()) name.value = it.name || "";
      if (!unit.value.trim()) unit.value = (it.unit || "pcs").toUpperCase();
      hint.textContent = it.new ? t("Belum di katalog — dibuat otomatis (stok 0)") : tf("Stok {0}: {1} {2}", whName(), num((it.stock || {})[wh()]).toLocaleString("en-SG"), it.unit || "");
      close();
    }
    inp.addEventListener("input", function () {
      hint.textContent = "";
      clearTimeout(timer);
      var q = inp.value.trim();
      if (q.length < 2) { close(); return; }
      timer = setTimeout(function () {
        var my = ++reqNo;
        fetch(searchUrl + "?q=" + encodeURIComponent(q), {headers: {"X-Requested-With": "fetch"}})
          .then(function (r) { return r.json(); })
          .then(function (d) { if (my !== reqNo) return; items = (d.results || []).slice(0, 12); active = items.length ? 0 : -1; render(); })
          .catch(function () {});
      }, 250);
    });
    inp.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { active = Math.min(active + 1, items.length - 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(active - 1, 0); render(); e.preventDefault(); }
      else if (e.key === "Enter") { if (items[active]) choose(items[active]); e.preventDefault(); }
      else if (e.key === "Escape") close();
    });
    inp.addEventListener("blur", function () { setTimeout(close, 150); });
  }

  // ------------------------------------------------------------ isi awal & tombol
  LINES.forEach(function (v) { (v.section === "service" ? svcBody : matBody).appendChild(v.section === "service" ? svcRow(v) : matRow(v)); });
  if (!matBody.children.length) matBody.appendChild(matRow());
  if (!svcBody.children.length) svcBody.appendChild(svcRow());
  function applyPreset(k) {
    if (!PRESETS[k]) return;
    termBody.innerHTML = "";
    PRESETS[k].terms.forEach(function (t) { termBody.appendChild(termRow(t)); });
    recalc();
  }
  if (TERMS.length) TERMS.forEach(function (t) { termBody.appendChild(termRow(t)); });
  else applyPreset("full");

  document.querySelectorAll(".js-ptx-add").forEach(function (b) {
    b.addEventListener("click", function () {
      var tr = b.dataset.sec === "service" ? svcRow() : matRow();
      (b.dataset.sec === "service" ? svcBody : matBody).appendChild(tr);
      var f = tr.querySelector("input:not([type=hidden]), textarea"); if (f) f.focus();
      recalc();
    });
  });
  $("ptx-add-term").addEventListener("click", function () { termBody.appendChild(termRow({basis: "total", due_days: 30})); recalc(); });
  $("ptx-preset").addEventListener("change", function () {
    if (this.value && (!termBody.children.length || window.confirm(tf('Ganti termin dengan pilihan "{0}"?', PRESETS[this.value].name)))) applyPreset(this.value);
    this.value = "";
  });
  form.addEventListener("click", function (e) {
    var del = e.target.closest(".js-del");
    if (del) { var row = del.closest("tr"); partsOf(row).forEach(function (p) { p.remove(); }); row.remove(); recalc(); }
    var add = e.target.closest(".js-set-add");
    if (add) {
      var main = add.closest("tr"), parts = partsOf(main), part = matRow({qty: 1, set: 1});
      (parts.length ? parts[parts.length - 1] : main).insertAdjacentElement("afterend", part);
      part.querySelector("[name='m_code']").focus();
      recalc();
    }
    var c = e.target.closest("[data-confirm-click]");
    if (c && !window.confirm(c.dataset.confirmClick)) e.preventDefault();
  });
  form.addEventListener("input", recalc);
  form.addEventListener("change", recalc);
  recalc();
})();
