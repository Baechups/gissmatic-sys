// Scan serial number pakai kamera (surat jalan & detail penjualan).
// Tombol "Scan SN" ditambahkan di bawah setiap <textarea class="sn-list" name="sn-..">. Hasil scan → 1 SN per baris.
(function () {
  var areas = Array.prototype.slice.call(document.querySelectorAll('textarea.sn-list[name^="sn-"]'));
  if (!areas.length) return;
  var LIB = document.currentScript && document.currentScript.dataset.lib;

  function lines(ta) { return ta.value.split(/\r?\n/).map(function (s) { return s.trim(); }).filter(Boolean); }
  function target(ta) {
    var q = document.querySelector('[name="qty-' + ta.name.slice(3) + '"]');
    var v = q ? q.value : ta.dataset.target;
    var n = parseInt(v, 10);
    return isNaN(n) ? 0 : n;
  }
  function label(ta) {
    var tr = ta.closest("tr"), b = tr && (tr.querySelector("b") || tr.querySelector("td"));
    return b ? b.textContent.trim() : "";
  }

  // Ambil SN dari isi barcode. Label DataMatrix/ANSI MH10 berisi beberapa field (pemisah GS/RS atau "+"):
  // field berawalan "S" = serial number. Barcode biasa → seluruh teks.
  function extractSN(raw) {
    var t = (raw || "").replace(/^\[\)>\x1e\d{2}/, "").trim();
    var parts = t.split(/[\x1d\x1e\x04+]/).map(function (s) { return s.trim(); }).filter(Boolean);
    if (parts.length > 1) {
      for (var i = 0; i < parts.length; i++) {
        var m = parts[i].match(/^S([A-Z0-9].*)$/i);
        if (m) return m[1].trim();
      }
    }
    return t;
  }

  function counter(ta, el) {
    var n = lines(ta).length, t = target(ta);
    el.textContent = t ? n + "/" + t : (n ? n + " SN" : "");
    el.classList.toggle("is-done", t > 0 && n >= t);
  }

  areas.forEach(function (ta) {
    var bar = document.createElement("div");
    bar.className = "sn-scan-bar";
    bar.innerHTML = '<button type="button" class="btn btn-sm sn-scan-btn">&#128247; Scan SN</button><span class="sn-count"></span>';
    ta.insertAdjacentElement("afterend", bar);
    var cnt = bar.querySelector(".sn-count");
    counter(ta, cnt);
    ta.addEventListener("input", function () { counter(ta, cnt); });
    var q = document.querySelector('[name="qty-' + ta.name.slice(3) + '"]');
    if (q) q.addEventListener("input", function () { counter(ta, cnt); });
    bar.querySelector("button").addEventListener("click", function () { open(ta, cnt); });
  });

  // ---- panel kamera ----
  var modal, scanner, cur, curCnt, last = "", lastAt = 0, closing = false;
  function build() {
    modal = document.createElement("div");
    modal.className = "sn-modal";
    modal.innerHTML = '<div class="sn-modal-box"><div class="sn-modal-head"><span class="sn-title"></span><span class="sn-progress"></span></div>' +
      '<div id="sn-reader" class="sn-reader"></div><div class="sn-msg" role="status" aria-live="polite"></div><ol class="sn-got"></ol>' +
      '<div class="sn-modal-actions"><button type="button" class="btn sn-torch" hidden>&#128294; ' + t("Lampu") + '</button>' +
      '<button type="button" class="btn btn-primary sn-done">' + t("Selesai") + '</button></div></div>';
    document.body.appendChild(modal);
    modal.querySelector(".sn-done").addEventListener("click", close);
    modal.addEventListener("click", function (e) { if (e.target === modal) close(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !modal.hidden) close(); });
    var torchOn = false;
    modal.querySelector(".sn-torch").addEventListener("click", function () {
      torchOn = !torchOn;
      try { scanner.applyVideoConstraints({ advanced: [{ torch: torchOn }] }); } catch (err) { /* tidak didukung */ }
    });
  }
  function msg(text, kind) {
    var m = modal.querySelector(".sn-msg");
    m.textContent = text;
    m.className = "sn-msg" + (kind ? " is-" + kind : "");
  }
  function refresh() {
    var got = lines(cur), t = target(cur);
    modal.querySelector(".sn-progress").textContent = t ? got.length + "/" + t : got.length + " SN";
    modal.querySelector(".sn-got").innerHTML = got.slice(-6).map(function (s) {
      return "<li>" + s.replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }) + "</li>";
    }).join("");
    counter(cur, curCnt);
  }
  function beep(ok) {
    try {
      var ctx = beep.ctx || (beep.ctx = new (window.AudioContext || window.webkitAudioContext)());
      var o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = ok ? 1500 : 300; g.gain.value = 0.08;
      o.connect(g); g.connect(ctx.destination); o.start(); o.stop(ctx.currentTime + (ok ? 0.08 : 0.25));
    } catch (err) { /* tanpa suara */ }
    if (navigator.vibrate) navigator.vibrate(ok ? 60 : [60, 60, 60]);
  }
  function onScan(text) {
    var now = Date.now();
    if (text === last && now - lastAt < 2000) return;   // barcode sama masih di depan kamera
    last = text; lastAt = now;
    var sn = extractSN(text);
    if (!sn) return;
    var got = lines(cur);
    if (got.some(function (s) { return s.toLowerCase() === sn.toLowerCase(); })) {
      beep(false); msg(tf("{0} sudah ada — tidak ditambahkan", sn), "warn"); return;
    }
    cur.value = got.concat([sn]).join("\n");
    cur.dispatchEvent(new Event("input", { bubbles: true }));
    beep(true); msg(tf("{0} ditambahkan", sn), "ok"); refresh();
    var t = target(cur);
    if (t && got.length + 1 >= t) { msg(tf("Semua {0} SN sudah terisi", t), "ok"); setTimeout(close, 900); }
  }
  function loadLib(cb) {
    if (window.Html5Qrcode) return cb();
    var s = document.createElement("script");
    s.src = LIB; s.onload = cb;
    s.onerror = function () { msg(t("Pembaca barcode gagal dimuat. Periksa koneksi lalu coba lagi."), "err"); };
    document.head.appendChild(s);
  }
  function open(ta, cnt) {
    if (!modal) build();
    cur = ta; curCnt = cnt; last = ""; closing = false;
    modal.querySelector(".sn-title").textContent = "Scan SN · " + label(ta);
    modal.querySelector(".sn-torch").hidden = true;
    modal.hidden = false; document.body.classList.add("sn-modal-open");
    refresh(); msg(t("Menyalakan kamera…"));
    if (!window.isSecureContext) { msg(t("Kamera hanya bisa dipakai lewat https."), "err"); return; }
    loadLib(function () {
      var F = window.Html5QrcodeSupportedFormats;
      scanner = new window.Html5Qrcode("sn-reader", {
        verbose: false,
        formatsToSupport: [F.CODE_128, F.CODE_39, F.CODE_93, F.QR_CODE, F.DATA_MATRIX, F.EAN_13, F.ITF],
        experimentalFeatures: { useBarCodeDetectorIfSupported: true }
      });
      scanner.start({ facingMode: "environment" }, {
        fps: 10,
        qrbox: function (w, h) { return { width: Math.floor(w * 0.85), height: Math.floor(Math.min(h * 0.6, w * 0.5)) }; }
      }, onScan, function () { /* belum terbaca, abaikan */ }).then(function () {
        msg(t("Arahkan kamera ke barcode SN"));
        try {
          var caps = scanner.getRunningTrackCapabilities();
          modal.querySelector(".sn-torch").hidden = !(caps && caps.torch);
        } catch (err) { /* tanpa lampu */ }
      }).catch(function () {
        msg(t("Kamera tidak bisa dibuka. Izinkan akses kamera di browser, atau ketik/scan SN dengan scanner USB."), "err");
      });
    });
  }
  // Untuk uji tanpa kamera: SNScan.feed("teks barcode") saat panel terbuka.
  window.SNScan = { extractSN: extractSN, feed: function (t) { if (modal && !modal.hidden) onScan(t); } };

  function close() {
    if (closing || !modal || modal.hidden) return;
    closing = true;
    var done = function () { modal.hidden = true; document.body.classList.remove("sn-modal-open"); closing = false; if (cur) cur.focus(); };
    if (scanner && scanner.isScanning) scanner.stop().then(function () { scanner.clear(); done(); }, done);
    else done();
  }
})();
