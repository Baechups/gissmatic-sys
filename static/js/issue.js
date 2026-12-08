// Form Barang Keluar (v1.10.52): baris barang dengan saran SKU + stok bebas gudang terpilih. Server memeriksa ulang stok.
(function () {
  var form = document.getElementById("issue-form");
  if (!form) return;
  var body = document.getElementById("issue-lines"), whSel = document.getElementById("i-wh");
  var lookup = form.dataset.lookup, tmpl = body.querySelector("tr.line").cloneNode(true);
  function fmt(n) { return (Math.round(n * 100) / 100).toLocaleString("en-SG"); }
  function url(q) { return lookup + (lookup.indexOf("?") < 0 ? "?" : "&") + "q=" + encodeURIComponent(q) + "&wh=" + encodeURIComponent(whSel.value); }

  function bind(tr) {
    var inp = tr.querySelector("[name='sku']"), list = tr.querySelector(".ac-list"), name = tr.querySelector(".js-name"),
        free = tr.querySelector(".js-free"), qty = tr.querySelector("[name='qty']");
    var items = [], timer = null, reqNo = 0, picked = null;
    function close() { list.hidden = true; }
    function showFree() {
      var over = picked && picked.free !== null && parseFloat(qty.value || 0) > picked.free;
      free.textContent = picked && picked.free !== null ? fmt(picked.free) + " " + (picked.unit || "") : "–";
      free.style.color = over ? "var(--danger)" : "";
      free.style.fontWeight = over ? "700" : "";
    }
    function choose(it) {
      picked = it; inp.value = it.sku; name.textContent = it.name || ""; close(); showFree();
    }
    function fetchItems(q, exact) {
      var no = ++reqNo;
      fetch(url(q), {headers: {"X-Requested-With": "fetch"}}).then(function (r) { return r.json(); }).then(function (d) {
        if (no !== reqNo) return;
        items = d.results || [];
        var hit = items.filter(function (it) { return it.sku.toUpperCase() === q.toUpperCase(); })[0];
        if (exact) { if (hit) choose(hit); return; }
        list.innerHTML = "";
        items.forEach(function (it) {
          var row = document.createElement("div"); row.className = "ac-item";
          var s = document.createElement("span"); s.className = "sku"; s.textContent = it.sku;
          var m = document.createElement("div"); m.className = "meta";
          m.textContent = (it.free === null ? "" : tf("Stok bebas {0} {1}", fmt(it.free), it.unit || "") + " · ") + (it.name || "");
          row.appendChild(s); row.appendChild(m);
          row.addEventListener("mousedown", function (e) { e.preventDefault(); choose(it); });
          list.appendChild(row);
        });
        list.hidden = !items.length;
      });
    }
    inp.addEventListener("input", function () {
      picked = null; name.textContent = ""; showFree();
      clearTimeout(timer);
      var q = inp.value.trim();
      if (q.length < 2) { close(); return; }
      timer = setTimeout(function () { fetchItems(q, false); }, 200);
    });
    inp.addEventListener("blur", function () { setTimeout(close, 150); });
    qty.addEventListener("input", showFree);
    tr.refresh = function () { if (inp.value.trim()) fetchItems(inp.value.trim(), true); };
    tr.refresh();
  }

  body.querySelectorAll("tr.line").forEach(bind);
  document.getElementById("issue-add").addEventListener("click", function () {
    var tr = tmpl.cloneNode(true);
    tr.querySelectorAll("input").forEach(function (i) { i.value = ""; });
    tr.querySelector(".js-name").textContent = ""; tr.querySelector(".js-free").textContent = "–";
    body.appendChild(tr); bind(tr); tr.querySelector("[name='sku']").focus();
  });
  body.addEventListener("click", function (e) {
    if (!e.target.classList.contains("js-del")) return;
    var tr = e.target.closest("tr");
    if (body.querySelectorAll("tr.line").length > 1) tr.remove();
    else tr.querySelectorAll("input").forEach(function (i) { i.value = ""; });
  });
  whSel.addEventListener("change", function () { body.querySelectorAll("tr.line").forEach(function (tr) { tr.refresh(); }); });
})();
