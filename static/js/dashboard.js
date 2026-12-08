/* Dashboard: grafik Arus Penjualan (garis + tooltip) dan konsentrasi pelanggan. SVG tanpa library. */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var data = JSON.parse((document.getElementById("mx-series") || {}).textContent || "[]");
  var cust = JSON.parse((document.getElementById("mx-cust") || {}).textContent || "[]");
  var LINES = [
    { key: "sales", name: t("Penjualan"), color: "#d6336c" },
    { key: "paid", name: t("Pembayaran masuk"), color: "#519e60" },
    { key: "receivable", name: t("Piutang"), color: "#3c4eb3" },
    { key: "count", name: t("Jumlah transaksi"), color: "#a5a5bd", right: true, dash: "4 4" }
  ];

  function el(tag, attrs, parent) {
    var n = document.createElementNS(NS, tag);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function short(v) {
    var a = Math.abs(v), s, u = "";
    if (a >= 1e9) { s = v / 1e9; u = " B"; } else if (a >= 1e6) { s = v / 1e6; u = " M"; }
    else if (a >= 1e3) { s = v / 1e3; u = " K"; } else s = v;
    return (Math.round(s * 10) / 10).toLocaleString("en-SG") + u;
  }
  function rp(v) { return "S$ " + (v).toLocaleString("en-SG", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function niceMax(v) {
    if (v <= 0) return 1;
    var e = Math.pow(10, Math.floor(Math.log10(v)));
    var steps = [1, 2, 4, 6, 8, 10];
    for (var i = 0; i < steps.length; i++) if (v <= steps[i] * e) return steps[i] * e;
    return 10 * e;
  }
  function smooth(pts) {               // kurva halus (monotone-ish) seperti desain
    if (pts.length < 2) return "";
    var d = "M" + pts[0][0] + "," + pts[0][1];
    for (var i = 1; i < pts.length; i++) {
      var p0 = pts[i - 1], p1 = pts[i], cx = (p0[0] + p1[0]) / 2;
      d += " C" + cx + "," + p0[1] + " " + cx + "," + p1[1] + " " + p1[0] + "," + p1[1];
    }
    return d;
  }

  /* ---------- grafik utama ---------- */
  var box = document.getElementById("mx-chart");
  var legend = document.getElementById("mx-legend");
  var range = 24, hidden = {};

  if (legend) {
    LINES.forEach(function (L) {
      var b = document.createElement("button");
      b.type = "button";
      b.innerHTML = '<i style="border-color:' + L.color + '"></i>' + L.name;
      b.onclick = function () { hidden[L.key] = !hidden[L.key]; b.classList.toggle("off", !!hidden[L.key]); draw(); };
      legend.appendChild(b);
    });
  }
  document.querySelectorAll(".mx-seg button").forEach(function (b) {
    b.onclick = function () {
      document.querySelectorAll(".mx-seg button").forEach(function (x) { x.classList.remove("on"); });
      b.classList.add("on"); range = +b.dataset.range; draw();
    };
  });

  function draw() {
    if (!box || !data.length) return;
    box.innerHTML = "";
    var rows = data.slice(-range);
    var W = box.clientWidth || 800, H = W < 560 ? 240 : 300;
    var m = { l: 58, r: 44, t: 16, b: 28 };
    var iw = W - m.l - m.r, ih = H - m.t - m.b;
    var money = LINES.filter(function (L) { return !L.right && !hidden[L.key]; });
    var maxL = niceMax(Math.max.apply(null, rows.map(function (r) {
      return Math.max.apply(null, money.map(function (L) { return r[L.key]; }).concat([0]));
    })));
    var maxR = niceMax(Math.max.apply(null, rows.map(function (r) { return r.count; })) || 1);
    var x = function (i) { return m.l + (rows.length === 1 ? iw / 2 : iw * i / (rows.length - 1)); };
    var yL = function (v) { return m.t + ih - ih * v / maxL; };
    var yR = function (v) { return m.t + ih - ih * v / maxR; };

    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img" }, box);
    for (var g = 0; g <= 4; g++) {                       // garis bantu + label sumbu
      var gy = m.t + ih * g / 4;
      el("line", { x1: m.l, x2: W - m.r, y1: gy, y2: gy, class: "mx-grid-l" }, svg);
      el("text", { x: m.l - 10, y: gy + 4, "text-anchor": "end", class: "mx-ax" }, svg).textContent = short(maxL * (4 - g) / 4);
      if (!hidden.count) el("text", { x: W - m.r + 10, y: gy + 4, class: "mx-ax" }, svg).textContent = Math.round(maxR * (4 - g) / 4);
    }
    var every = Math.ceil(rows.length / (W < 560 ? 4 : 8));
    rows.forEach(function (r, i) {
      if (i % every === 0 || i === rows.length - 1)
        el("text", { x: x(i), y: H - 6, "text-anchor": i === 0 ? "start" : i === rows.length - 1 ? "end" : "middle", class: "mx-ax" }, svg).textContent = r.label;
    });
    // garis target bulan terbaru (seperti garis putus merah muda di desain)
    var last = rows[rows.length - 1];
    if (!hidden.sales) {
      el("line", { x1: m.l, x2: W - m.r, y1: yL(last.sales), y2: yL(last.sales), class: "mx-ref" }, svg);
      var tag = el("g", {}, svg);
      el("rect", { x: 2, y: yL(last.sales) - 9, width: m.l - 8, height: 18, rx: 4, class: "mx-tagbg" }, tag);
      el("text", { x: (m.l - 6) / 2 + 2, y: yL(last.sales) + 4, "text-anchor": "middle", class: "mx-tag" }, tag).textContent = short(last.sales);
    }
    LINES.forEach(function (L) {
      if (hidden[L.key]) return;
      var y = L.right ? yR : yL;
      var pts = rows.map(function (r, i) { return [x(i), y(r[L.key])]; });
      el("path", { d: smooth(pts), fill: "none", stroke: L.color, "stroke-width": L.right ? 1.5 : 2.2,
                   "stroke-dasharray": L.dash || "", "stroke-linecap": "round" }, svg);
      var e = pts[pts.length - 1];
      el("circle", { cx: e[0], cy: e[1], r: 3.5, fill: L.color }, svg);
    });

    // tooltip + garis vertikal
    var guide = el("line", { y1: m.t, y2: m.t + ih, class: "mx-guide", visibility: "hidden" }, svg);
    var dots = LINES.map(function (L) { return el("circle", { r: 4, class: "mx-hov", stroke: L.color, "stroke-width": 2, visibility: "hidden" }, svg); });
    var tip = document.createElement("div");
    tip.className = "mx-tip"; box.appendChild(tip);
    var hit = el("rect", { x: m.l, y: m.t, width: iw, height: ih, fill: "transparent" }, svg);
    function show(evt) {
      var rect = svg.getBoundingClientRect();
      var px = (evt.touches ? evt.touches[0].clientX : evt.clientX) - rect.left;
      var i = Math.max(0, Math.min(rows.length - 1, Math.round((px - m.l) / iw * (rows.length - 1))));
      var r = rows[i], gx = x(i);
      guide.setAttribute("x1", gx); guide.setAttribute("x2", gx); guide.setAttribute("visibility", "visible");
      var html = "<b>" + r.title + "</b>";
      LINES.forEach(function (L, k) {
        if (hidden[L.key]) { dots[k].setAttribute("visibility", "hidden"); return; }
        dots[k].setAttribute("cx", gx); dots[k].setAttribute("cy", (L.right ? yR : yL)(r[L.key]));
        dots[k].setAttribute("visibility", "visible");
        html += '<div><i style="border-color:' + L.color + '"></i>' + L.name + "<span>" + (L.right ? r[L.key] + " trx" : rp(r[L.key])) + "</span></div>";
      });
      tip.innerHTML = html; tip.style.display = "block";
      var tw = tip.offsetWidth, left = gx + 14;
      if (left + tw > W - 4) left = gx - tw - 14;
      tip.style.left = Math.max(4, left) + "px";
      tip.style.top = m.t + 8 + "px";
    }
    function hide() {
      tip.style.display = "none"; guide.setAttribute("visibility", "hidden");
      dots.forEach(function (d) { d.setAttribute("visibility", "hidden"); });
    }
    hit.addEventListener("mousemove", show);
    hit.addEventListener("touchstart", show, { passive: true });
    hit.addEventListener("touchmove", show, { passive: true });
    hit.addEventListener("mouseleave", hide);
  }

  /* ---------- konsentrasi pelanggan: batang porsi + garis kumulatif ---------- */
  function drawConc() {
    var c = document.getElementById("mx-conc");
    if (!c || !cust.length) return;
    c.innerHTML = "";
    var W = c.clientWidth || 300, H = 120, pad = 4;
    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H }, c);
    var bw = (W - pad * 2) / cust.length;
    var max = Math.max.apply(null, cust.map(function (r) { return r.share; })) || 1;
    var pts = [];
    cust.forEach(function (r, i) {
      var h = (H - 14) * 0.6 * r.share / max;
      var bx = pad + i * bw + bw * 0.22;
      el("rect", { x: bx, y: H - h, width: bw * 0.56, height: h, rx: 2, fill: "#5b6fd6" }, svg)
        .appendChild(el("title", {})).textContent = r.name + ": " + r.share + "%";
      pts.push([bx + bw * 0.28, (H - 6) - (H - 14) * r.cum / 100]);
    });
    el("path", { d: smooth(pts), fill: "none", stroke: "#d6336c", "stroke-width": 2 }, svg);
    pts.forEach(function (p) { el("circle", { cx: p[0], cy: p[1], r: 2.6, fill: "#d6336c" }, svg); });
  }

  draw(); drawConc();
  var rt;
  window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(function () { draw(); drawConc(); }, 120); });
})();
