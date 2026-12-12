// Termin pembayaran penjualan barang (v1.10.60): DP / pelunasan. Kosong = normal (1 invoice, TOP pelanggan).
// Nilai di sini hanya pratinjau (dari total di form) — server menghitung DPP & GST tiap termin.
(function () {
  var body = document.getElementById("term-lines");
  if (!body) return;
  function data(id) { var e = document.getElementById(id); return e ? JSON.parse(e.textContent) : null; }
  var TERMS = data("terms-data") || [], PRESETS = data("term-presets") || {}, CONDS = data("term-conditions") || [];
  function rupiah(t) { return parseFloat(String(t || "").replace(/[^\d.-]/g, "")) || 0; }   // "S$ 58,100.00"
  function pct(v) { return parseFloat(v) || 0; }
  function rp(v) { return (window.ERPCur ? window.ERPCur.sym() : "S$") + " " + (v).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : s; return d.innerHTML; }
  function row(v) {
    v = v || {};
    var opts = CONDS.map(function (c) { return '<option' + (c === v.condition ? " selected" : "") + ">" + esc(c) + "</option>"; }).join("");
    var tr = document.createElement("tr");
    tr.className = "line";
    tr.innerHTML = '<td><input class="input" name="t_label" value="' + esc(v.label) + '" placeholder="' + t("Mis.") + ' DOWN PAYMENT 50%"></td>' +
      '<td><input class="input num" name="t_pct" type="number" step="any" min="0" max="100" value="' + esc(v.percent == null || v.percent === "" ? "" : pct(v.percent)) + '"></td>' +
      '<td><select class="input" name="t_cond">' + opts + "</select></td>" +
      '<td><input class="input num" name="t_days" type="number" min="0" value="' + esc(v.due_days == null ? 0 : v.due_days) + '"></td>' +
      '<td class="num js-tval">S$ 0.00</td><td><button class="btn btn-sm btn-danger js-tdel" type="button" title="' + t("Hapus termin") + '">✕</button></td>';
    return tr;
  }
  function chips(active) {
    document.querySelectorAll("#term-chips .term-chip").forEach(function (c) { c.classList.toggle("on", c.dataset.k === active); });
  }
  function recalc() {
    var total = rupiah((document.getElementById("t-dpp") || document.getElementById("q-sub") || {}).textContent), sum = 0;
    body.querySelectorAll("tr.line").forEach(function (tr) {
      var p = pct(tr.querySelector("[name='t_pct']").value);
      sum += p;
      tr.querySelector(".js-tval").textContent = rp(total * p / 100);
    });
    var n = body.children.length, chk = document.getElementById("term-check");
    document.getElementById("term-table").hidden = !n;
    chk.innerHTML = n ? '<span class="badge ' + (sum === 100 ? "b-ok" : "b-warn") + '"></span>' : "";
    if (n) chk.firstChild.textContent = sum === 100 ? tf("Jumlah {0}%", sum) : tf("Jumlah {0}% — harus 100%", sum);
    if (!n) chips("");
  }
  function apply(k) {
    body.innerHTML = "";
    if (k && PRESETS[k]) PRESETS[k].terms.forEach(function (t) { body.appendChild(row(t)); });
    chips(k);
    recalc();
  }
  document.getElementById("term-chips").addEventListener("click", function (e) {
    var c = e.target.closest(".term-chip");
    if (c) apply(c.dataset.k);
  });
  document.getElementById("term-add").addEventListener("click", function () {
    body.appendChild(row({condition: CONDS[0], due_days: 0})); recalc();
  });
  body.addEventListener("click", function (e) {
    if (e.target.closest(".js-tdel")) { e.target.closest("tr").remove(); recalc(); }
  });
  body.addEventListener("input", recalc);
  TERMS.forEach(function (t) { body.appendChild(row(t)); });
  var tot = document.getElementById("t-dpp") || document.getElementById("q-sub");
  if (tot && window.MutationObserver) new MutationObserver(recalc).observe(tot, {childList: true, characterData: true, subtree: true});
  recalc();
})();
