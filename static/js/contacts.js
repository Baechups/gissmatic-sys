// Pilih Attn dari kontak pelanggan (form penawaran & penawaran project). Boleh lebih dari satu orang.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var cust = $("id_customer"), attn = $("id_attn"), phone = $("id_phone"), email = $("id_email"), hidden = $("id_new_contacts");
  if (!cust || !attn) return;
  var info = JSON.parse(($("cust-info") || {}).textContent || "{}");
  var added = [];   // "+ orang baru" yang belum tersimpan: {cust, name, position, phone, email, save}
  var TITLE = /^(bpk|bp|bapak|pak|ibu|bu|mr|mrs|ms|miss|sdr|saudara|mbak|mas)\b\.?\s*/i;
  function key(n) { return String(n || "").trim().replace(TITLE, "").toLowerCase().replace(/[^a-z0-9]/g, ""); }
  function esc(t) { var d = document.createElement("div"); d.textContent = t == null ? "" : String(t); return d.innerHTML; }

  var box = document.createElement("div");
  box.className = "attn-picker full";
  var host = attn.closest(".field") || attn.parentNode;
  host.parentNode.insertBefore(box, host);

  function people() {
    var c = info[cust.value] || {};
    return (c.contacts || []).concat(added.filter(function (a) { return a.cust === cust.value; }));
  }
  function selected() { return attn.value.split(/[,;]/).map(function (s) { return s.trim(); }).filter(Boolean); }
  function findPerson(name) {
    var k = key(name);
    return people().filter(function (p) { return key(p.name) === k; })[0] || null;
  }
  // Telp & email mengikuti orang pertama yang dipilih; kosong → telepon/email kantor
  function fillContact() {
    var c = info[cust.value] || {}, first = findPerson(selected()[0] || "");
    if (phone) phone.value = (first && first.phone) || c.phone || "";
    if (email) email.value = (first && first.email) || c.email || "";
  }
  function render() {
    if (!cust.value) { box.innerHTML = ""; return; }
    var sel = selected().map(key);
    var html = '<label class="ap-label">' + t("Pilih Attn") + ' <span class="muted">' + t("— klik nama untuk memilih / membatalkan") + '</span></label><div class="ap-chips">';
    people().forEach(function (p, i) {
      var on = sel.indexOf(key(p.name)) >= 0;
      html += '<button type="button" class="ap-chip' + (on ? " on" : "") + '" data-i="' + i + '">' + (on ? "✓ " : "") + esc(p.name) +
        (p.position ? " <small>" + esc(p.position) + "</small>" : "") + "</button>";
    });
    html += '<button type="button" class="ap-chip add js-ap-new">' + t("+ orang baru") + '</button></div>' +
      '<div class="ap-new" hidden><div class="ap-grid"><input class="input js-ap-name" placeholder="' + t("Nama, mis. Bpk. Hendra") + '">' +
      '<input class="input js-ap-pos" placeholder="' + t("Bagian") + '"><input class="input js-ap-phone" placeholder="' + t("HP") + '"><input class="input js-ap-email" placeholder="Email"></div>' +
      '<label class="ap-save"><input type="checkbox" class="js-ap-save" checked> ' + t("Simpan ke data kontak PT ini") + '</label> ' +
      '<button type="button" class="btn btn-sm js-ap-add">' + t("Tambah") + '</button> <button type="button" class="btn btn-sm js-ap-cancel">' + t("Batal") + '</button></div>';
    box.innerHTML = html;
  }
  function syncHidden() {
    if (hidden) hidden.value = JSON.stringify(added.filter(function (a) { return a.cust === cust.value; }));
  }

  box.addEventListener("click", function (e) {
    var chip = e.target.closest(".ap-chip[data-i]");
    if (chip) {
      var p = people()[parseInt(chip.dataset.i, 10)], sel = selected(), k = key(p.name);
      var idx = sel.map(key).indexOf(k);
      if (idx >= 0) sel.splice(idx, 1); else sel.push(p.name);
      attn.value = sel.join(", ");
      fillContact(); render();
      return;
    }
    if (e.target.closest(".js-ap-new")) { box.querySelector(".ap-new").hidden = false; box.querySelector(".js-ap-name").focus(); return; }
    if (e.target.closest(".js-ap-cancel")) { box.querySelector(".ap-new").hidden = true; return; }
    if (e.target.closest(".js-ap-add")) {
      var name = box.querySelector(".js-ap-name").value.trim();
      if (!name) { box.querySelector(".js-ap-name").focus(); return; }
      if (!findPerson(name)) added.push({ cust: cust.value, name: name, position: box.querySelector(".js-ap-pos").value.trim(),
        phone: box.querySelector(".js-ap-phone").value.trim(), email: box.querySelector(".js-ap-email").value.trim(),
        save: box.querySelector(".js-ap-save").checked });
      var sel2 = selected();
      if (sel2.map(key).indexOf(key(name)) < 0) sel2.push(name);
      attn.value = sel2.join(", ");
      syncHidden(); fillContact(); render();
    }
  });
  attn.addEventListener("input", render);
  // Ganti pelanggan: script form sudah mengisi Attn = kontak utama; di sini telp/email ikut kontak itu
  cust.addEventListener("change", function () { syncHidden(); fillContact(); render(); });
  render();
})();
