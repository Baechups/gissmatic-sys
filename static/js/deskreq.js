// Pilihan "Requests" di form Desk: buka dokumen yang dipilih
(function () {
  var sel = document.getElementById("qd-requests");
  if (sel) sel.addEventListener("change", function () { if (sel.value) window.location.href = sel.value; });
})();
