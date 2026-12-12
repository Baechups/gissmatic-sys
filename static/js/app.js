// ERP Gissmatic — interaksi kecil tanpa framework.
// v1.10.112: t("teks Indonesia") → terjemahan bila user memilih bahasa lain (kamus window.ERP_T dari base.html).
window.t = function (s) { return (window.ERP_T && window.ERP_T[s]) || s; };
// tf("Hapus {0} dari {1}?", a, b): seperti t(), lalu {0} {1} … diganti argumen berikutnya.
window.tf = function (s) {
  var a = arguments;
  return window.t(s).replace(/\{(\d+)\}/g, function (m, i) { return a[+i + 1] === undefined ? m : a[+i + 1]; });
};
(function () {
  "use strict";

  // Menu ponsel
  document.addEventListener("click", function (e) {
    if (e.target.closest(".menu-toggle")) document.body.classList.toggle("nav-open");
    else if (e.target.closest(".scrim")) document.body.classList.remove("nav-open");
  });

  // Cegah klik ganda: nonaktifkan tombol submit setelah formulir dikirim.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (form.dataset.submitted === "1") { e.preventDefault(); return; }
    var confirmMsg = form.dataset.confirm;
    if (confirmMsg && !window.confirm(confirmMsg)) { e.preventDefault(); return; }
    if ((form.getAttribute("method") || "").toLowerCase() === "post") {
      form.dataset.submitted = "1";
      var submitter = e.submitter;
      if (submitter && submitter.name) {
        var h = document.createElement("input");
        h.type = "hidden"; h.name = submitter.name; h.value = submitter.value;
        form.appendChild(h);
      }
      form.querySelectorAll("button[type=submit], input[type=submit]").forEach(function (b) {
        b.disabled = true; b.classList.add("is-busy");
      });
    }
  });

  // Dialog konfirmasi (batal transaksi, void pembayaran)
  document.addEventListener("click", function (e) {
    var opener = e.target.closest("[data-open-dialog]");
    if (opener) {
      var d = document.getElementById(opener.dataset.openDialog);
      if (d && d.showModal) { d.showModal(); e.preventDefault(); }
    }
    var closer = e.target.closest("[data-close-dialog]");
    if (closer) { closer.closest("dialog").close(); e.preventDefault(); }
  });

  // Jam berjalan di halaman absensi
  var clock = document.querySelector("[data-clock]");
  if (clock) {
    var tick = function () {
      var now = new Date();
      var opts = { timeZone: "Asia/Singapore", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
      clock.textContent = now.toLocaleTimeString("id-ID", opts).replace(/\./g, ":");
    };
    tick(); setInterval(tick, 1000);
  }

  // ---- Formset sederhana: [data-formset=prefix] + <template data-row> + [data-add-row] ----
  document.querySelectorAll("[data-formset]").forEach(function (box) {
    var prefix = box.dataset.formset;
    var total = document.getElementById("id_" + prefix + "-TOTAL_FORMS");
    var tpl = box.querySelector("template[data-row]");
    var tbody = box.querySelector("tbody");
    box.addEventListener("click", function (e) {
      if (e.target.closest("[data-add-row]")) {
        e.preventDefault();
        var idx = parseInt(total.value, 10);
        var tmp = document.createElement("tbody");
        tmp.innerHTML = tpl.innerHTML.replace(/__prefix__/g, idx).trim();
        var tr = tmp.firstElementChild; tbody.appendChild(tr); total.value = idx + 1;
        var first = tr.querySelector("input:not([type=hidden]),select,textarea"); if (first) first.focus();
      }
      var rm = e.target.closest(".js-remove");
      if (rm && !box.closest("#sale-editor") && !document.getElementById("q-editor")) {
        e.preventDefault();
        var row = rm.closest("tr"), del = row.querySelector("input[name$='-DELETE']");
        if (del) { del.checked = true; row.style.display = "none"; } else row.remove();
      }
    });
  });

  // ---- Mata uang dokumen: pelanggan lokal = SGD, overseas = EUR ----
  // Form memuat <script id="doc-cur" type="application/json">{"eur": [id pelanggan overseas], "cur": "SGD"}</script>
  // (tag {% doc_currency %}). Mata uang mengikuti pelanggan yang dipilih (#id_customer); tanpa pilihan = "cur".
  window.ERPCur = (function () {
    var cfg = null, eur = {};
    function load() {
      if (cfg) return;
      var el = document.getElementById("doc-cur");
      try { cfg = el ? JSON.parse(el.textContent) : {}; } catch (e) { cfg = {}; }
      (cfg.eur || []).forEach(function (id) { eur[String(id)] = 1; });
    }
    var SYM = { SGD: "S$", EUR: "€", USD: "US$" };
    function f(v) { return parseFloat(String(v == null ? "" : v).replace(",", ".")) || 0; }
    var api = {
      // Urutan: pilihan mata uang di form (#id_currency, penawaran) → dokumen bermata uang tetap (penjualan dari
      // penawaran) → penawaran yang dipilih di form penjualan → jenis pelanggan → mata uang dokumen tersimpan
      code: function () {
        load();
        var sel = document.getElementById("id_currency");
        if (sel && sel.value) return sel.value;
        if (cfg.fixed) return cfg.cur || "SGD";
        var q = document.getElementById("id_quotation");
        if (q && q.value && cfg.q && cfg.q[q.value]) return cfg.q[q.value];
        var c = document.getElementById("id_customer");
        if (c && c.value && !sel) return eur[c.value] ? "EUR" : "SGD";
        return cfg.cur || "SGD";
      },
      sym: function () { return SYM[api.code()] || "S$"; },
      usd: function () { var u = document.getElementById("id_usd_rate"); return (u && f(u.value)) || f(cfg.usd); },
      // Pengali harga dasar (mata uang price list) → mata uang dokumen, lewat EUR.
      // rate = S$ per 1 EUR; kurs US$ per 1 EUR dari #id_usd_rate / dokumen.
      fx: function (listCur, rate) {
        var d = api.code(), per = { EUR: 1, SGD: f(rate), USD: api.usd() };
        listCur = listCur || "SGD";
        if (listCur === d) return 1;
        return per[listCur] && per[d] ? per[d] / per[listCur] : 0;
      },
      money: function (n) { return api.sym() + " " + (n).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); },
      paint: function () {
        document.querySelectorAll(".js-cur-sym").forEach(function (e) { e.textContent = api.sym(); });
        document.querySelectorAll(".js-cur-code").forEach(function (e) { e.textContent = api.code(); });
      },
      // fn dipanggil saat mata uang dokumen berganti (pelanggan / pilihan mata uang / penawaran asal)
      watch: function (fn) {
        ["id_customer", "id_currency", "id_quotation"].forEach(function (id) {
          var c = document.getElementById(id);
          if (c) c.addEventListener("change", function () { api.paint(); if (fn) fn(); });
        });
        api.paint();
      }
    };
    return api;
  })();

  // ---- Harga dari price list: P1 × kurs (ke mata uang dokumen) × faktor, bulat ke atas ----
  window.ERPPrice = {
    num: function (v) { var x = parseFloat(String(v == null ? "" : v).replace(",", ".")); return isNaN(x) ? 0 : x; },
    calc: function (p1, cur, rate, factor, roundTo) {
      p1 = this.num(p1); if (!p1) return null;
      var base = p1 * window.ERPCur.fx(cur, rate) * this.num(factor);
      var step = this.num(roundTo) || 1;
      return Math.ceil(base / step - 1e-9) * step;
    },
    label: function (p1, cur) {
      p1 = this.num(p1); if (!p1) return "";
      return cur === "EUR" ? "P1 € " + p1.toLocaleString("en-SG", { maximumFractionDigits: 2 })
                           : "Net S$ " + (p1).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    },
    norm: function (t) { return String(t || "").replace(/[\s-]/g, "").toUpperCase(); },
    // Cari type persis (tanpa spasi/tanda hubung) lewat endpoint pencarian; cb(item|null)
    exact: function (url, text, cb) {
      var self = this, key = self.norm(text);
      if (key.length < 3) { cb(null); return; }
      fetch(url + "?q=" + encodeURIComponent(text.trim()), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) { cb((d.results || []).filter(function (it) { return self.norm(it.sku) === key; })[0] || null); })
        .catch(function () { cb(null); });
    },
    // Faktor level: Pn = P1 × (1 − step%)^(n−1), lalu minus m% → × (1 − m/100)
    // FP = (1 + up%) × (1 − step%)^(n−1) × (1 − minus%)
    levelFactor: function (lvl, minus, step, up) {
      return (1 + this.num(up) / 100) * Math.pow(1 - this.num(step) / 100, this.num(lvl) - 1) * (1 - this.num(minus) / 100);
    },
    levelText: function (lvl, minus, up) {
      if (String(lvl) === "0") return "Manual";
      var m = this.num(minus), u = this.num(up);
      return (u ? "Up " + String(u).replace(".", ",") + "% " : "") + "P" + lvl + (m ? " −" + String(m).replace(".", ",") + "%" : "");
    },
    // opts: root, rowSel, rateEl, levelEl, minusEl, factorEl (manual), step, roundTo, onChange
    bind: function (o) {
      var self = this;
      var manualBox = document.getElementById("manual-factor-box");
      var info = document.querySelector(".js-level-info");
      function headerLevel() { return o.levelEl ? o.levelEl.value || "1" : "0"; }
      function headerMinus() { return o.minusEl ? o.minusEl.value || "0" : "0"; }
      function headerUp() { return o.upEl ? o.upEl.value || "0" : "0"; }
      function rowUp(tr) { var el = tr.querySelector(".js-up"); return el && el.value !== "" ? el.value : headerUp(); }
      function rowLevel(tr) { var el = tr.querySelector(".js-lvl"); return el && el.value !== "" ? el.value : headerLevel(); }
      function rowMinus(tr) { var el = tr.querySelector(".js-minus"); return el && el.value !== "" ? el.value : headerMinus(); }
      function rowFactor(tr) {
        var lvl = rowLevel(tr), f = tr.querySelector(".js-factor");
        if (lvl === "0") {
          var own = tr.querySelector(".js-lvl") && tr.querySelector(".js-lvl").value === "0";
          var v = own && f && f.value !== "" ? f.value : (o.factorEl ? o.factorEl.value : 1);
          return self.num(v) || 0;
        }
        return self.levelFactor(lvl, rowMinus(tr), o.step, rowUp(tr));
      }
      // Ongkir per 1 pc (penawaran) — ditambahkan ke @Price setelah pembulatan
      function rowShip(tr) { var e = tr.querySelector(".js-ship"); return e ? Math.max(0, (Math.round((self.num(e.value)) * 100) / 100)) : 0; }
      function basePrice(tr) {
        var p1 = tr.querySelector(".js-p1"), cur = tr.querySelector(".js-cur");
        if (!p1 || !p1.value) return null;
        return self.calc(p1.value, cur && cur.value ? cur.value : "SGD", o.rateEl ? o.rateEl.value : 1, rowFactor(tr), o.roundTo);
      }
      function rowPrice(tr) { var b = basePrice(tr); return b == null ? null : b + rowShip(tr); }
      // Dropdown baris yang masih "default" menampilkan nilai default atas (abu-abu); penanda ● / ○
      var HDR = { ".js-up": function () { return o.upEl; }, ".js-lvl": function () { return o.levelEl; }, ".js-minus": function () { return o.minusEl; } };
      function isOwn(tr) { return [".js-up", ".js-lvl", ".js-minus"].some(function (c) { var e = tr.querySelector(c); return e && e.value !== ""; }); }
      function syncRow(tr) {
        Object.keys(HDR).forEach(function (c) {
          var el = tr.querySelector(c), h = HDR[c]();
          if (!el) return;
          var opt = el.querySelector('option[value=""]');
          if (opt && h && h.selectedIndex >= 0) opt.textContent = h.options[h.selectedIndex].text;
          el.classList.toggle("is-default", el.value === "");
        });
        var st = tr.querySelector(".js-lvl-state"), rs = tr.querySelector(".js-lvl-reset"), own = isOwn(tr);
        if (st) { st.className = "js-lvl-state " + (own ? "lvl-own" : "lvl-def"); st.textContent = own ? t("● diatur sendiri") : t("○ ikut default"); }
        if (rs) rs.hidden = !own;
      }
      function update(tr, force) {
        syncRow(tr);
        var price = tr.querySelector(".js-price"), lab = tr.querySelector(".js-p1-label");
        var f = tr.querySelector(".js-factor"), lvlEl = tr.querySelector(".js-lvl"), manualRow = tr.querySelector(".js-row-manual");
        var fac = rowFactor(tr), lvl = rowLevel(tr);
        if (manualRow) manualRow.hidden = !(lvlEl && lvlEl.value === "0");
        if (f && !(lvlEl && lvlEl.value === "0")) f.value = (Math.round(fac * 1e8) / 1e8).toString();
        var v = rowPrice(tr);
        if (lab) {
          var p1 = tr.querySelector(".js-p1"), cur = tr.querySelector(".js-cur"), src = tr.dataset.plsrc || "";
          if (v != null) {
            var curv = cur && cur.value ? cur.value : "SGD", base = self.num(p1.value) * fac;
            var sym = window.ERPCur.sym();
            var mid = curv === "EUR" && window.ERPCur.code() !== "EUR" ? " · € " + base.toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "";
            lab.innerHTML = self.levelText(lvl, rowMinus(tr), rowUp(tr)) + " (FP " +
              fac.toLocaleString("en-SG", { maximumFractionDigits: 4 }) + ")" + mid +
              (rowShip(tr) ? " = " + sym + " " + basePrice(tr).toLocaleString("en-SG") + " + " + t("ongkir") + " " + sym + " " + rowShip(tr).toLocaleString("en-SG") : "") +
              " = <b>" + sym + " " + v.toLocaleString("en-SG") + "</b>" +
              (src ? "<br><small>" + src.replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }) + "</small>" : "");
          } else lab.innerHTML = tr.dataset.plmiss === "1" ? "<small>" + t("Tidak ada di price list — isi P1 manual") + "</small>" : "";
        }
        if (v != null && (force || !price.value || price.dataset.auto === "1")) { price.value = v; price.dataset.auto = "1"; }
      }
      // Baris tanpa P1: mata uang harga dasar ikut mata uang dokumen (pelanggan lokal S$, overseas €)
      function defaultCur(tr) {
        var p1 = tr.querySelector(".js-p1"), cur = tr.querySelector(".js-cur");
        if (p1 && cur && !p1.value) cur.value = window.ERPCur.code();
      }
      function init(tr) {
        defaultCur(tr);
        var price = tr.querySelector(".js-price");
        var v = rowPrice(tr);
        if (v != null && self.num(price.value) === v) price.dataset.auto = "1";
        price.addEventListener("input", function () { price.dataset.auto = "0"; });
        var ship = tr.querySelector(".js-ship");
        if (ship) {
          tr.dataset.shipPrev = String(rowShip(tr));
          var hs = function () {
            var prev = self.num(tr.dataset.shipPrev), now = rowShip(tr);
            tr.dataset.shipPrev = String(now);
            if (basePrice(tr) == null) {
              // Tanpa P1 (harga diketik manual): selisih ongkir langsung ditambahkan ke @Price
              if (price.value !== "") price.value = Math.max(0, (Math.round((self.num(price.value) + now - prev) * 100) / 100));
            } else update(tr, true);
            o.onChange && o.onChange();
          };
          ship.addEventListener("input", hs); ship.addEventListener("change", hs);
        }
        tr.querySelectorAll(".js-p1, .js-cur, .js-factor, .js-lvl, .js-minus, .js-up").forEach(function (el) {
          var h = function () {
            // Satu dropdown baris diubah → baris ini "diatur sendiri": dropdown lain dikunci ke nilai yang sedang berlaku
            if (el.value !== "" && (el.classList.contains("js-up") || el.classList.contains("js-lvl") || el.classList.contains("js-minus"))) {
              [[".js-up", rowUp], [".js-lvl", rowLevel], [".js-minus", rowMinus]].forEach(function (x) {
                var e = tr.querySelector(x[0]); if (e && e !== el && e.value === "") e.value = x[1](tr);
              });
            }
            if (el.classList.contains("js-p1")) { tr.dataset.plsrc = tr.dataset.plsrc && el.value ? t("P1 diubah manual") : ""; tr.dataset.plmiss = ""; }
            update(tr, true); o.onChange && o.onChange();
          };
          el.addEventListener("input", h); el.addEventListener("change", h);
        });
        var reset = tr.querySelector(".js-lvl-reset");
        if (reset) reset.addEventListener("click", function () {
          [".js-up", ".js-lvl", ".js-minus"].forEach(function (c) { var e = tr.querySelector(c); if (e) e.value = ""; });
          update(tr, true); o.onChange && o.onChange();
        });
        update(tr, false);
      }
      // Baris ikut pengaturan atas bila salah satu dari Up/Level/Minus baris masih "= atas"
      function followsHeader(tr) {
        return [".js-up", ".js-lvl", ".js-minus"].some(function (c) { var el = tr.querySelector(c); return !el || el.value === ""; });
      }
      function headerChanged(ev) {
        if (manualBox) manualBox.hidden = headerLevel() !== "0";
        if (o.minusEl) o.minusEl.disabled = headerLevel() === "0";
        if (o.upEl) o.upEl.disabled = headerLevel() === "0";
        if (info) {
          var lvl = headerLevel();
          info.innerHTML = lvl === "0" ? tf("Harga = P1 × kurs × <b>faktor manual</b>, dibulatkan ke atas ke S$ {0}.", Number(o.roundTo).toLocaleString("en-SG"))
            : tf("Harga = P1 × kurs × <b>{0}</b> (FP {1}), dibulatkan ke atas ke S$ {2}. Urutan: P1 dinaikkan (Up) dulu, lalu P2 = P1 −{3}%, P3 = P2 −{3}%, dst. <b>Default</b> dipakai otomatis untuk barang baru; tiap baris bisa diganti langsung di kolom P1. Mengganti default hanya mengubah baris bertanda ○ ikut default — baris ● diatur sendiri tidak ikut berubah. Harga tetap bisa diketik manual.",
              self.levelText(lvl, headerMinus(), headerUp()),
              self.levelFactor(lvl, headerMinus(), o.step, headerUp()).toLocaleString("en-SG", { maximumFractionDigits: 6 }),
              Number(o.roundTo).toLocaleString("en-SG"), String(self.num(o.step)).replace(".", ","));
        }
        var rows = 0, withP1 = 0;
        o.root.querySelectorAll(o.rowSel).forEach(function (tr) {
          var del = tr.querySelector("input[name$='-DELETE']");
          if (del && del.checked) return;
          var t = tr.querySelector(".js-type, .js-product");
          if (t && t.value.trim()) rows++;
          var p1 = tr.querySelector(".js-p1");
          if (p1 && p1.value) withP1++;
          // Up/Level/Minus/kurs atas diubah → harga baris yang ikut atas dihitung ulang (walau sebelumnya diketik manual)
          update(tr, !!ev && followsHeader(tr));
        });
        if (info && rows && !withP1) info.innerHTML += ' <b style="color:var(--danger)">' + t("Belum ada barang dengan P1 — Up/Level/Minus hanya mengubah harga barang yang punya P1 (dari price list atau diisi manual).") + '</b>';
        o.onChange && o.onChange();
      }
      [o.rateEl, o.levelEl, o.minusEl, o.upEl, o.factorEl].forEach(function (el) {
        if (el) { el.addEventListener("input", headerChanged); el.addEventListener("change", headerChanged); }
      });
      o.root.querySelectorAll(o.rowSel).forEach(init);
      headerChanged(null);
      // Pelanggan diganti → mata uang dokumen bisa berubah (lokal S$ / overseas €): hitung ulang semua baris ber-P1
      window.ERPCur.watch(function () {
        o.root.querySelectorAll(o.rowSel).forEach(function (tr) { defaultCur(tr); update(tr, true); });
        o.onChange && o.onChange();
      });
      return {
        init: init,
        apply: function (tr, pl) {
          var p1 = tr.querySelector(".js-p1"), cur = tr.querySelector(".js-cur");
          if (!p1) return;
          if (pl) {
            p1.value = pl.p1; if (cur) cur.value = pl.cur;
            tr.dataset.plsrc = "Price list" + (pl.src ? ": " + pl.src : ""); tr.dataset.plmiss = "";
            update(tr, true);
          } else {
            if (tr.dataset.plsrc && tr.dataset.plsrc.indexOf("Price list") === 0) { p1.value = ""; }
            tr.dataset.plsrc = ""; tr.dataset.plmiss = "1";
            update(tr, false);
          }
        }
      };
    }
  };

  // ---- Barang 1 set (v1.10.56) ----
  // Baris komponen (tr.set-part) = baris formset biasa dengan .js-set-of = indeks form baris setnya; qty = per set,
  // kolom harga disembunyikan (harga ikut baris set). Dipakai form penawaran, penawaran project & penjualan.
  window.ERPSet = {
    index: function (tr) { var m = /-(\d+)-/.exec((tr.querySelector(".js-set-of") || {}).name || ""); return m ? m[1] : null; },
    alive: function (tr) { var d = tr.querySelector("input[name$='-DELETE']"); return tr.isConnected && !(d && d.checked); },
    isPart: function (tr) { return tr.classList.contains("set-part"); },
    parts: function (tbody, main) {
      var i = this.index(main), self = this;
      return Array.prototype.filter.call(tbody.querySelectorAll("tr.set-part"), function (tr) {
        return tr.querySelector(".js-set-of").value === i && self.alive(tr);
      });
    },
    main: function (tbody, part) {
      var v = part.querySelector(".js-set-of").value, self = this;
      return Array.prototype.filter.call(tbody.querySelectorAll("tr.line:not(.set-part)"), function (tr) {
        return self.index(tr) === v;
      })[0] || null;
    },
    // qty set dari baris induk (untuk qty komponen = per set × qty set)
    setQty: function (tbody, part) { var m = this.main(tbody, part); return m ? window.ERPPrice.num(m.querySelector(".js-qty").value) : 0; },
    // label "SET · n barang" di baris set & "/set → total" di komponen; dipanggil dari recalc tiap form
    refresh: function (tbody) {
      var self = this, P = window.ERPPrice;
      tbody.querySelectorAll("tr.line").forEach(function (tr) {
        var cell = tr.querySelector("td"), tag = cell.querySelector(".js-set-tag");
        if (!tag) { tag = document.createElement("div"); tag.className = "set-tag js-set-tag"; cell.appendChild(tag); }
        if (self.isPart(tr)) {
          var total = P.num(tr.querySelector(".js-qty").value) * self.setQty(tbody, tr);
          tag.textContent = tf("Komponen · qty per set → {0}", (Math.round(total * 100) / 100).toLocaleString("en-SG"));
        } else {
          var n = self.alive(tr) ? self.parts(tbody, tr).length : 0;
          tag.textContent = n ? tf("SET · {0} barang", n + 1) : "";
        }
        tag.hidden = !tag.textContent;
      });
    },
    // o: {tbody, add: function () → baris baru (sudah ditambahkan & di-bind), change: function}
    bind: function (o) {
      var self = this;
      o.tbody.querySelectorAll("tr.line").forEach(function (tr) {
        var s = tr.querySelector(".js-set-of");
        if (s && s.value !== "") tr.classList.add("set-part");
      });
      o.tbody.addEventListener("click", function (e) {
        var add = e.target.closest(".js-set-add");
        if (add) {
          e.preventDefault();
          var main = add.closest("tr"), parts = self.parts(o.tbody, main), tr = o.add();
          tr.querySelector(".js-set-of").value = self.index(main);
          tr.querySelector(".js-qty").value = 1;
          tr.classList.add("set-part");
          (parts.length ? parts[parts.length - 1] : main).insertAdjacentElement("afterend", tr);
          var inp = tr.querySelector(".js-type, .js-product"); if (inp) inp.focus();
          o.change();
          return;
        }
        var rm = e.target.closest(".js-remove");          // baris set dihapus → komponennya ikut
        if (rm && !self.isPart(rm.closest("tr"))) {
          self.parts(o.tbody, rm.closest("tr")).forEach(function (p) {
            var del = p.querySelector("input[name$='-DELETE']");
            if (del) { del.checked = true; p.style.display = "none"; } else p.remove();
          });
          o.change();
        }
      });
    }
  };

  // ---- Editor baris penjualan ----
  var editor = document.getElementById("sale-editor");
  if (!editor) return;
  var products = JSON.parse(document.getElementById("products-data").textContent);
  var taxRate = parseFloat(editor.dataset.taxRate || "0");
  var totalForms = document.getElementById("id_lines-TOTAL_FORMS");
  var tbody = editor.querySelector("tbody");
  var tmpl = document.getElementById("line-template").innerHTML;
  var whSelect = document.getElementById("id_warehouse");
  var taxCheck = document.getElementById("id_tax_enabled");
  var shipEl = document.getElementById("id_shipping_cost");
  var pricer = window.ERPPrice.bind({ root: tbody, rowSel: "tr.line", rateEl: document.getElementById("id_eur_rate"),
    levelEl: document.getElementById("id_price_level"), minusEl: document.getElementById("id_price_minus"),
    upEl: document.getElementById("id_price_up"),
    factorEl: document.getElementById("id_price_factor"), step: (document.getElementById("price-calc") || {dataset: {}}).dataset.step || 5,
    roundTo: editor.dataset.round, onChange: function () { recalc(); } });

  function rupiah(n) { return window.ERPCur.money(n); }      // S$ / € sesuai pelanggan
  function num(v) { var x = parseFloat(String(v || "").replace(",", ".")); return isNaN(x) ? 0 : x; }
  function roundHalfUp(x) { return Math.sign(x) * Math.round(Math.abs(x) * 100 + 1e-7) / 100; }   // ke sen

  function noteHint(after, text) {              // catatan gudang (segel buka, bekas demo…) di bawah info stok
    var el = after.parentNode.querySelector(".js-stock-note");
    if (!text) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement("div"); el.className = "stock-note js-stock-note"; after.insertAdjacentElement("afterend", el); }
    el.textContent = "⚠ " + t("Catatan gudang") + ": " + text;
  }

  function recalc() {
    var sub = 0, disc = 0;
    var needed = {};
    var anyIndent = false;          // PO Indent (v1.10.34): ada barang indent → tampilkan pilihan pengiriman
    tbody.querySelectorAll("tr.line").forEach(function (tr) {
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del && del.checked) { tr.style.display = "none"; return; }
      var pid = tr.querySelector(".js-product").value.trim().toUpperCase();
      var pname = tr.querySelector(".js-pname");
      var part = window.ERPSet.isPart(tr);        // komponen set: qty = per set × qty set, harga ikut set
      var q = num(tr.querySelector(".js-qty").value) * (part ? window.ERPSet.setQty(tbody, tr) : 1);
      var p = part ? 0 : num(tr.querySelector(".js-price").value);
      var d = num(tr.querySelector(".js-disc").value);
      var gross = roundHalfUp(q * p);
      /* v1.10.99: diskon % atau S$ per baris — hanya satu isian yang tampil */
      var dType = tr.querySelector(".js-disc-type"), dAmt = tr.querySelector(".js-disc-amt"), dHint = tr.querySelector(".js-disc-hint");
      var fixed = !!dType && dType.value === "amt";
      if (dType) { tr.querySelector(".js-disc").hidden = fixed; dAmt.hidden = !fixed; }
      var dv = fixed ? Math.min(roundHalfUp(num(dAmt.value)), gross) : roundHalfUp(gross * d / 100);
      if (dHint) {
        var over = fixed && roundHalfUp(num(dAmt.value)) > gross;
        dHint.textContent = over ? t("Melebihi nilai baris") : fixed && dv && gross
          ? tf("= {0}% dari {1}", (dv * 100 / gross).toLocaleString("en-SG", { maximumFractionDigits: 2 }), rupiah(gross)) : "";
        dHint.style.color = over ? "var(--danger)" : "";
      }
      sub += gross; disc += dv;
      tr.querySelector(".js-line-total").textContent = rupiah(gross - dv);
      var hint = tr.querySelector(".stock-hint");
      if (pid && products[pid]) {
        needed[pid] = (needed[pid] || 0) + q;
        var booked = num((products[pid].booked || {})[whSelect.value]);
        var avail = num((products[pid].stock || {})[whSelect.value]);
        var waiting = num((products[pid].indent || {})[whSelect.value]);   // jatah pesanan indent lama
        hint.textContent = tf("Stok {0}: {1} {2}", (whSelect.options[whSelect.selectedIndex] || {}).text,
          avail.toLocaleString("en-SG"), products[pid].unit) +
          (booked ? " · " + tf("{0} dibooking penawaran", booked.toLocaleString("en-SG")) : "") +
          (waiting ? " · " + tf("{0} untuk pesanan indent", waiting.toLocaleString("en-SG")) : "");
        hint.classList.toggle("short", needed[pid] > avail - waiting);
        tr.querySelector(".js-unit").textContent = products[pid].unit;
        if (pname) pname.textContent = products[pid].name + (products[pid].new ? " (" + t("baru dari price list — dibuat otomatis, stok 0") + ")" : "");
        if (products[pid].nonstock) { hint.textContent = t("Barang non-stok — tidak mengurangi stok"); hint.classList.remove("short"); }
      } else { hint.textContent = ""; if (pname) pname.textContent = ""; tr.querySelector(".js-unit").textContent = ""; }
      noteHint(hint, pid && products[pid] ? products[pid].note : "");
      // Status barang Ready / Indent: otomatis dari stok gudang (dikurangi booking & pesanan indent), kecuali dipilih sendiri
      var sup = tr.querySelector(".js-supply");
      if (sup) {
        var stockItem = pid && products[pid] && !products[pid].nonstock;
        var freeOpen = !!pid && !products[pid];
        sup.parentNode.hidden = !(stockItem || (freeOpen && !(tr.querySelector(".js-free-kind[value=jasa]") || {}).checked));
        if (!sup.parentNode.hidden && sup.dataset.manual !== "1") {
          var freeQty = stockItem ? num((products[pid].stock || {})[whSelect.value]) - num((products[pid].booked || {})[whSelect.value]) -
            num((products[pid].indent || {})[whSelect.value]) : 0;
          sup.value = needed[pid] > freeQty || !stockItem ? "indent" : "ready";
        }
        sup.classList.toggle("is-indent", sup.value === "indent");
        if (!sup.parentNode.hidden && sup.value === "indent") anyIndent = true;
      }
      // Kode diketik bebas (tidak ada di katalog & price list) → barang non-stok + isian nama barang
      var free = tr.querySelector(".js-free");
      if (free) {
        var fn = free.querySelector(".js-free-name");
        var known = pid && products[pid];
        var open = !!pid && !known && (tr.dataset.chosen === window.ERPPrice.norm(tr.querySelector(".js-product").value) || !!(fn && fn.value));
        // baru muncul saat mengetik: kode diawali JASA/BIAYA/ONGKOS/SERVICE → pilih Jasa
        // (saat halaman dibuka pilihan dari server dipakai apa adanya — mis. baris jasa dari penawaran project)
        if (open && free.hidden && ready) {
          var jasa = /^\s*(jasa|biaya|ongkos|service)/i.test(tr.querySelector(".js-product").value);
          var pick = free.querySelector(".js-free-kind[value=" + (jasa ? "jasa" : "barang") + "]");
          if (pick) pick.checked = true;
        }
        free.hidden = !open;
        if (open && fn && !fn.value) fn.placeholder = tf("Nama barang, mis. {0}", tr.querySelector(".js-product").value.trim());
      }
    });
    window.ERPSet.refresh(tbody);
    var indentBox = document.getElementById("indent-box");
    if (indentBox) indentBox.hidden = !anyIndent;
    var ship = shipEl ? (Math.round((num(shipEl.value)) * 100) / 100) : 0;
    document.getElementById("t-ship").textContent = rupiah(ship);
    document.getElementById("t-ship-row").style.display = ship ? "" : "none";
    var dpp = sub - disc + ship;
    var tax = taxCheck && taxCheck.checked ? roundHalfUp(dpp * taxRate / 100) : 0;
    document.getElementById("t-sub").textContent = rupiah(sub);
    document.getElementById("t-disc").textContent = disc ? "- " + rupiah(disc) : rupiah(0);
    document.getElementById("t-dpp").textContent = rupiah(dpp);
    document.getElementById("t-tax").textContent = rupiah(tax);
    document.getElementById("t-tax-row").style.display = taxCheck && taxCheck.checked ? "" : "none";
    document.getElementById("t-total").textContent = rupiah(dpp + tax);
  }

  var searchUrl = editor.dataset.searchUrl;
  function esc(t) { var d = document.createElement("div"); d.textContent = t == null ? "" : String(t); return d.innerHTML; }
  function whName() { return (whSelect.options[whSelect.selectedIndex] || {}).text || ""; }

  function bindRow(tr) {
    var inp = tr.querySelector(".js-product");
    var list = tr.querySelector(".ac-list");
    var timer = null, items = [], active = -1, reqNo = 0;

    function close() { list.hidden = true; active = -1; }
    function choose(info) {
      products[info.sku] = info;
      products[info.sku.toUpperCase()] = info;
      inp.value = info.sku;
      tr.dataset.chosen = window.ERPPrice.norm(info.sku);
      close();
      pricer.apply(tr, info.pl || null);
      recalc();
      var price = tr.querySelector(".js-price");
      if (!price.value) price.focus();
    }
    function render() {
      if (!items.length) { list.innerHTML = '<div class="ac-empty">' + t("Barang tidak ditemukan") + '</div>'; list.hidden = false; return; }
      list.innerHTML = items.map(function (it, i) {
        var st = num((it.stock || {})[whSelect.value]);
        return '<div class="ac-item' + (i === active ? " active" : "") + '" data-i="' + i + '" title="' + esc(it.name) + '"><span class="sku">' + esc(it.sku) +
          '</span><div class="meta">' + (it.new ? t("Belum di katalog") + " · " : tf("Stok {0}: {1} {2}", esc(whName()), st.toLocaleString("en-SG"), esc(it.unit)) + " · ") +
          (it.pl ? esc(window.ERPPrice.label(it.pl.p1, it.pl.cur)) : t("tanpa P1")) +
          (it.note ? ' <span class="st-note" title="' + t("Catatan gudang") + '">⚠ ' + esc(it.note) + "</span>" : "") + '</div></div>';
      }).join("");
      list.hidden = false;
    }
    function search() {
      var q = inp.value.trim(), my = ++reqNo;
      fetch(searchUrl + "?q=" + encodeURIComponent(q), { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) { if (my !== reqNo) return; items = d.results || []; active = items.length ? 0 : -1; render(); })
        .catch(function () {});
    }
    inp.addEventListener("input", function () {
      clearTimeout(timer); timer = setTimeout(search, 200);
      if (!products[inp.value.trim().toUpperCase()]) recalc();
    });
    inp.addEventListener("focus", function () { if (!products[inp.value.trim().toUpperCase()]) search(); });
    inp.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { active = Math.min(active + 1, items.length - 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { active = Math.max(active - 1, 0); render(); e.preventDefault(); }
      else if (e.key === "Enter") { if (active >= 0 && items[active]) { choose(items[active]); } e.preventDefault(); }
      else if (e.key === "Escape") { close(); }
    });
    list.addEventListener("mousedown", function (e) {
      var el = e.target.closest(".ac-item");
      if (el) { e.preventDefault(); choose(items[parseInt(el.dataset.i, 10)]); }
    });
    inp.addEventListener("blur", function () { setTimeout(close, 150); });
    // Diketik lengkap tanpa memilih dari daftar → cari type persis agar P1 tetap terisi
    inp.addEventListener("change", function () {
      var key = window.ERPPrice.norm(inp.value);
      if (!key || key === tr.dataset.chosen) return;
      window.ERPPrice.exact(searchUrl, inp.value, function (it) {
        if (window.ERPPrice.norm(inp.value) !== key) return;
        if (it) choose(it); else { tr.dataset.chosen = key; pricer.apply(tr, null); recalc(); }
      });
    });

    var rm = tr.querySelector(".js-remove");
    if (rm) rm.addEventListener("click", function (e) {
      e.preventDefault();
      var del = tr.querySelector("input[name$='-DELETE']");
      if (del) { del.checked = true; } else { tr.remove(); }
      recalc();
    });
  }

  function newRow() {
    var idx = parseInt(totalForms.value, 10);
    var html = tmpl.replace(/__prefix__/g, idx);
    var tmp = document.createElement("tbody");
    tmp.innerHTML = html.trim();
    var tr = tmp.firstElementChild;
    tbody.appendChild(tr);
    totalForms.value = idx + 1;
    bindRow(tr);
    pricer.init(tr);
    return tr;
  }
  document.getElementById("add-line").addEventListener("click", function (e) {
    e.preventDefault();
    newRow().querySelector(".js-product").focus();
    recalc();
  });
  window.ERPSet.bind({ tbody: tbody, add: newRow, change: recalc });

  tbody.querySelectorAll("tr.line").forEach(bindRow);
  editor.addEventListener("input", function (e) {      // Ready/Indent dipilih sendiri → tidak diubah otomatis lagi
    if (e.target.classList && e.target.classList.contains("js-supply")) e.target.dataset.manual = "1";
  }, true);
  editor.querySelectorAll(".js-supply").forEach(function (s) { if (s.value) s.dataset.manual = "1"; });
  editor.addEventListener("input", recalc);
  editor.addEventListener("change", function (e) { if (e.target.classList.contains("js-disc-type")) recalc(); });
  if (whSelect) whSelect.addEventListener("change", recalc);
  if (taxCheck) taxCheck.addEventListener("change", recalc);
  var ready = false;
  recalc();
  ready = true;
})();

// Dropdown bisa diketik: <select data-search> → kotak ketik + daftar saran (select asli tetap dikirim)
(function () {
  function norm(s) { return (s || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, ""); }
  function enhance(sel) {
    if (sel.dataset.searchReady) return;
    sel.dataset.searchReady = "1";
    var wrap = document.createElement("div"); wrap.className = "combo";
    sel.parentNode.insertBefore(wrap, sel); wrap.appendChild(sel);
    sel.classList.add("combo-native"); sel.tabIndex = -1;
    var inp = document.createElement("input");
    inp.type = "text"; inp.className = "input combo-input"; inp.autocomplete = "off";
    inp.placeholder = sel.dataset.search || t("Ketik untuk mencari…");
    inp.setAttribute("role", "combobox"); inp.setAttribute("aria-expanded", "false");
    var list = document.createElement("ul"); list.className = "combo-list"; list.hidden = true;
    wrap.insertBefore(inp, sel); wrap.appendChild(list);
    var opts = [], active = -1, shown = [];
    function load() {
      opts = Array.prototype.filter.call(sel.options, function (o) { return o.value !== ""; })
        .map(function (o) { return { v: o.value, t: o.text, n: norm(o.text) }; });
    }
    function label() { var o = sel.options[sel.selectedIndex]; return o && o.value ? o.text : ""; }
    function close() { list.hidden = true; inp.setAttribute("aria-expanded", "false"); active = -1; }
    function render(q) {
      var words = norm(q).split(/\s+/).filter(Boolean);
      shown = opts.filter(function (o) { return words.every(function (w) { return o.n.indexOf(w) >= 0; }); });
      var total = shown.length; shown = shown.slice(0, 60);
      list.innerHTML = "";
      if (!total) { list.innerHTML = '<li class="combo-empty">' + t("Tidak ditemukan") + '</li>'; }
      shown.forEach(function (o, i) {
        var li = document.createElement("li"); li.textContent = o.t; li.dataset.i = i;
        if (o.v === sel.value) li.classList.add("sel");
        li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(i); });
        list.appendChild(li);
      });
      if (total > shown.length) {
        var more = document.createElement("li"); more.className = "combo-empty";
        more.textContent = tf("… {0} lainnya, ketik lebih spesifik", total - shown.length); list.appendChild(more);
      }
      active = shown.length && words.length ? 0 : -1; mark();
      list.hidden = false; inp.setAttribute("aria-expanded", "true");
    }
    function mark() {
      list.querySelectorAll("li[data-i]").forEach(function (li) { li.classList.toggle("active", +li.dataset.i === active); });
      var a = list.querySelector("li.active"); if (a) a.scrollIntoView({ block: "nearest" });
    }
    function pick(i) {
      var o = shown[i]; if (!o) return;
      if (sel.value !== o.v) { sel.value = o.v; sel.dispatchEvent(new Event("change", { bubbles: true })); }
      inp.value = o.t; close();
    }
    load(); inp.value = label();
    inp.addEventListener("focus", function () { load(); inp.select(); render(""); });
    inp.addEventListener("input", function () { render(inp.value); });
    inp.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") { e.preventDefault(); if (list.hidden) render(inp.value); active = Math.min(active + 1, shown.length - 1); mark(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); active = Math.max(active - 1, 0); mark(); }
      else if (e.key === "Enter") { if (!list.hidden && active >= 0) { e.preventDefault(); pick(active); } }
      else if (e.key === "Escape") { inp.value = label(); close(); }
    });
    inp.addEventListener("blur", function () { setTimeout(function () { inp.value = label(); close(); }, 120); });
    sel.addEventListener("change", function () { if (document.activeElement !== inp) inp.value = label(); });
    sel.addEventListener("invalid", function () { inp.focus(); });
  }
  window.ERPCombo = enhance;
  document.querySelectorAll("select[data-search]").forEach(enhance);
})();

// Pilih banyak (checkbox) + hapus massal
document.querySelectorAll(".js-bulk").forEach(function (form) {
  var items = Array.prototype.slice.call(document.querySelectorAll('.js-bulk-item[form="' + form.id + '"]'));
  var all = document.querySelector(".js-bulk-all"), n = form.querySelector(".js-bulk-n");
  function sync() {
    var picked = items.filter(function (c) { return c.checked; });
    items.forEach(function (c) { var tr = c.closest("tr"); if (tr) tr.classList.toggle("is-picked", c.checked); });
    n.textContent = picked.length; form.hidden = picked.length === 0;
    if (all) { all.checked = items.length > 0 && picked.length === items.length; all.indeterminate = picked.length > 0 && picked.length < items.length; all.disabled = items.length === 0; }
  }
  items.forEach(function (c) { c.addEventListener("change", sync); });
  if (all) all.addEventListener("change", function () { items.forEach(function (c) { c.checked = all.checked; }); sync(); });
  form.querySelector(".js-bulk-clear").addEventListener("click", function () { items.forEach(function (c) { c.checked = false; }); sync(); });
  form.addEventListener("submit", function (e) {
    var k = items.filter(function (c) { return c.checked; }).length;
    var noun = form.dataset.noun || t("penawaran");
    if (!k || !window.confirm(tf("Hapus {0} {1} yang dipilih? Tindakan ini tidak bisa dibatalkan.", k, noun))) e.preventDefault();
  });
  sync();
});

// Export penjualan: tampilkan isian tanggal/bulan/tahun sesuai periode
(function () {
  document.querySelectorAll("form.js-export").forEach(function (f) {
    function sync() {
      var p = (f.querySelector("input[name=period]:checked") || {}).value || "month";
      f.querySelectorAll("[data-for]").forEach(function (el) { el.hidden = el.dataset.for !== p; });
    }
    f.querySelectorAll("input[name=period]").forEach(function (r) { r.addEventListener("change", sync); });
    sync();
  });
})();

// Pilih QTT di Penjualan baru → muat ulang form dengan isian dari penawaran
(function () {
  document.querySelectorAll("select[data-nav-param]").forEach(function (sel) {
    sel.addEventListener("change", function () {
      var u = new URL(window.location.href), k = sel.dataset.navParam;
      if (sel.value) u.searchParams.set(k, sel.value); else u.searchParams.delete(k);
      window.location.href = u.toString();
    });
  });
})();
