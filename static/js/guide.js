/* Halaman Panduan (v1.10.16): cari kata di panduan (sorot, jumlah per bagian, Enter = hasil berikutnya,
   Shift+Enter = sebelumnya, Esc = hapus) dan tombol Cetak / PDF. */
(function () {
  "use strict";
  var box = document.getElementById("guide"), input = document.getElementById("g-q"), info = document.getElementById("g-count");
  if (!box || !input) return;
  var toc = document.querySelectorAll(".g-toc a[href^='#']");
  var marks = [], cur = -1, timer = null;

  function clear() {
    marks.forEach(function (m) {
      var p = m.parentNode;
      if (!p) return;
      p.replaceChild(m.firstChild, m);
      p.normalize();
    });
    marks = []; cur = -1;
  }

  function wrap(node, q) {
    var i = node.data.toLowerCase().indexOf(q);
    while (i >= 0) {
      var hit = node.splitText(i);
      node = hit.splitText(q.length);
      var m = document.createElement("mark");
      m.className = "g-hit";
      hit.parentNode.replaceChild(m, hit);
      m.appendChild(hit);
      marks.push(m);
      i = node.data.toLowerCase().indexOf(q);
    }
  }

  function setToc(counts, active) {
    toc.forEach(function (a) {
      var n = a.querySelector(".n"), c = counts[a.getAttribute("href").slice(1)] || 0;
      n.hidden = !active || !c;
      n.textContent = c;
      a.classList.toggle("dim", active && !c);
    });
  }

  function go(i) {
    if (!marks.length) return;
    if (cur >= 0) marks[cur].classList.remove("on");
    cur = (i + marks.length) % marks.length;
    marks[cur].classList.add("on");
    marks[cur].scrollIntoView({ block: "center" });
    info.textContent = (cur + 1) + " / " + marks.length;
  }

  function search() {
    clear();
    var q = input.value.trim().toLowerCase();
    if (q.length < 2) { info.textContent = ""; setToc({}, false); return; }
    var walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT), nodes = [], n;
    while ((n = walk.nextNode())) if (n.data.toLowerCase().indexOf(q) >= 0) nodes.push(n);
    nodes.forEach(function (t) { wrap(t, q); });
    var counts = {};
    marks.forEach(function (m) {
      var s = m.closest("section.g-sec");
      if (s) counts[s.id] = (counts[s.id] || 0) + 1;
    });
    setToc(counts, true);
    if (marks.length) go(0); else info.textContent = t("Tidak ditemukan");
  }

  input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(search, 200); });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") {
      e.preventDefault();
      clearTimeout(timer);
      if (!marks.length || cur < 0) search(); else go(cur + (e.shiftKey ? -1 : 1));
    } else if (e.key === "Escape") { input.value = ""; search(); }
  });

  var pr = document.querySelector("[data-print]");
  if (pr) pr.addEventListener("click", function () { window.print(); });
})();
