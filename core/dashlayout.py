"""Dashboard yang bisa diatur sendiri (v1.10.23; ringkas + pilih widget sendiri v1.10.65).
Bawaan hanya 3 kartu angka (Penjualan bulan ini, Pembayaran masuk, Piutang); widget lain dinyalakan per user
lewat panel "Atur widget" / petak "+ Tambah widget", dihapus lewat menu ⋯, diurutkan dengan tahan-geser.
Disimpan per user di User.dashboard_layout = {"v": 2, "show": [kunci tampil, urut], "size": {kunci: 1|2|3}}.
Isian lama (v1.10.23, tanpa "v": 2) dianggap kosong → kembali ke bawaan ringkas.
Widget yang tampil tetap mengikuti hak akses (syarat di WIDGETS)."""
from django.utils.translation import gettext as _

VERSION = 2

# (kunci, label, keterangan di panel, ukuran bawaan 1=¼ / 2=½ / 3=penuh, syarat tampil, tampil bawaan)
WIDGETS = [
    ("penjualan", "Penjualan bulan ini", "bawaan", 1, lambda c: c["can_sales"], lambda c: True),
    ("pembayaran", "Pembayaran masuk", "bawaan", 1, lambda c: c["can_sales"], lambda c: True),
    ("piutang", "Piutang", "bawaan", 1, lambda c: c["can_sales"], lambda c: True),
    ("harian", "Penjualan harian", "hari ini + grafik 14 hari terakhir", 2, lambda c: c["can_sales"], None),
    ("arus", "Arus Penjualan", "grafik penjualan / pembayaran / piutang 2 tahun", 3, lambda c: c["can_sales"], None),
    ("kpi", "Angka lain", "lewat & jatuh tempo 7 hari, margin laba / stok rendah", 2, lambda c: c["can_sales"], None),
    ("umur", "Umur Piutang", "", 1, lambda c: c["can_sales"], None),
    ("pelanggan", "Pelanggan Teratas", "12 bulan", 1, lambda c: c["can_sales"], None),
    ("kategori", "Penjualan per Kategori", "12 bulan", 1, lambda c: c["can_sales"], None),
    ("transaksi", "Transaksi Terbaru", "", 3, lambda c: c["can_sales"], None),
    ("followup", "Penawaran perlu follow up", "", 3, lambda c: c["can_sales"] and "followups" in c, None),
    ("stok", "Stok rendah", "", 2, lambda c: c["can_stock"], lambda c: not c["can_sales"]),
    ("kas", "Pengeluaran Kas", "bulan ini", 1, lambda c: c["can_sales"] and "mx_cash" in c, None),
]
LABELS = {w[0]: w[1] for w in WIDGETS}


def clean(data):
    """Rapikan isian dari browser: hanya kunci widget yang dikenal, ukuran 1–3."""
    data = data if isinstance(data, dict) else {}
    show = [k for k in data.get("show") or [] if k in LABELS]
    size = {k: int(v) for k, v in (data.get("size") or {}).items() if k in LABELS and str(v) in ("1", "2", "3")}
    return {"v": VERSION, "show": list(dict.fromkeys(show)), "size": size}


def arrange(layout, ctx):
    """→ (widget tampil [{key,label,size}], semua pilihan untuk panel [{key,label,desc,on}]) untuk user ini."""
    avail = [w for w in WIDGETS if w[4](ctx)]
    saved = isinstance(layout, dict) and layout.get("v") == VERSION
    layout = clean(layout) if saved else {"show": [w[0] for w in avail if w[5] and w[5](ctx)], "size": {}}
    by_key = {w[0]: w for w in avail}
    shown = [{"key": k, "label": _(by_key[k][1]), "size": layout["size"].get(k, by_key[k][3])}
             for k in layout["show"] if k in by_key]
    on = {w["key"] for w in shown}
    choices = [{"key": w[0], "label": _(w[1]), "desc": _(w[2]) if w[2] else "", "on": w[0] in on} for w in avail]
    return shown, choices
