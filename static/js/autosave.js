// Draft otomatis penawaran baru: isian dikirim diam-diam ke server tiap ada perubahan (jeda 3 detik)
// dan saat halaman ditinggal (pindah menu, tutup tab, HP dikunci). Nomor QTT baru diambil saat Simpan.
(function () {
  var form = document.querySelector("form[data-autosave-url]");
  if (!form) return;
  var url = form.dataset.autosaveUrl, kind = form.dataset.kind;
  var idEl = form.querySelector('[name="autosave_id"]'), status = document.querySelector(".autosave-status");
  // Kunci per halaman: simpanan beruntun (termasuk sendBeacon saat halaman ditinggal sebelum id diterima) → 1 draft
  var keyEl = document.createElement("input");
  keyEl.type = "hidden"; keyEl.name = "autosave_key";
  keyEl.value = (window.crypto && crypto.randomUUID) ? crypto.randomUUID()
    : Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
  form.appendChild(keyEl);
  var dirty = false, timer = null, submitting = false, busy = false;

  function payload() { var fd = new FormData(form); fd.set("kind", kind); return fd; }
  function show(text) { if (status) { status.hidden = false; status.textContent = text; } }

  function save() {
    if (!dirty || submitting) return;
    if (busy) { timer = setTimeout(save, 1500); return; }
    busy = true; dirty = false;
    fetch(url, { method: "POST", body: payload(), credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        busy = false;
        if (j && j.id) { idEl.value = j.id; show(tf("✓ Draft otomatis tersimpan {0}", j.saved_at)); }
      })
      .catch(function () { busy = false; dirty = true; });
  }

  function changed() {
    if (submitting) return;
    dirty = true;
    clearTimeout(timer);
    timer = setTimeout(save, 3000);
  }
  form.addEventListener("input", changed);
  form.addEventListener("change", changed);
  form.addEventListener("submit", function () { submitting = true; clearTimeout(timer); });

  function flush() {
    if (!dirty || submitting || !navigator.sendBeacon) return;
    clearTimeout(timer);
    navigator.sendBeacon(url, payload());
    dirty = false;
  }
  window.addEventListener("pagehide", flush);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "hidden") flush(); });
})();
