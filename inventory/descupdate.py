"""Ganti deskripsi (nama) barang secara massal dari Excel/CSV.

Kolom yang dikenali (baris judul, tidak peka huruf besar):
- kode : sku / order number / article number / mlfb / product / type / kode
- deskripsi : deskripsi baru / description / product description / deskripsi / desc / nama baru
Baris dengan deskripsi kosong dilewati. Kode barang (SKU) tidak diubah.
"""
import csv
import io

from django.db import transaction
from django.utils import timezone

from core import audit

from .models import Product

NAME_MAX = 500
CODE_KEYS = ["sku", "order number", "order no", "order no.", "article number", "article no.", "mlfb", "product",
             "product number", "type", "kode", "kode barang", "part number"]
DESC_KEYS = ["deskripsi baru", "description", "product description", "deskripsi", "desc", "nama baru",
             "short description", "product description (en)"]


def norm_code(s):
    return "".join(str(s or "").upper().split()).replace("-", "")


def _rows_from_file(path, name):
    low = name.lower()
    if low.endswith(".csv"):
        raw = open(path, "rb").read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t") if text.strip() else csv.excel
        for r in csv.reader(io.StringIO(text), dialect):
            yield r
        return
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            for r in ws.iter_rows(values_only=True):
                yield ["" if v is None else str(v) for v in r]
            yield None  # pemisah sheet
    finally:
        wb.close()   # mode read_only menahan file terbuka (di Windows file tidak bisa dihapus)


def parse(path, name):
    """→ list of (kode, deskripsi) dan daftar peringatan."""
    pairs, warnings = [], []
    ci = di = None
    for r in _rows_from_file(path, name):
        if r is None:
            ci = di = None
            continue
        cells = [c.strip() for c in r]
        if ci is None:
            low = [c.lower() for c in cells]
            c_idx = next((low.index(k) for k in CODE_KEYS if k in low), None)
            d_idx = next((low.index(k) for k in DESC_KEYS if k in low), None)
            if c_idx is not None and d_idx is not None and c_idx != d_idx:
                ci, di = c_idx, d_idx
            continue
        code = cells[ci] if ci < len(cells) else ""
        desc = " ".join((cells[di] if di < len(cells) else "").split())
        if code and desc:
            pairs.append((code, desc))
    if not pairs:
        warnings.append("Tidak ditemukan baris judul berisi kolom kode (SKU / Order number) dan Deskripsi / Description.")
    return pairs, warnings


def plan(pairs):
    """Cocokkan ke barang; → dict ringkasan + daftar perubahan [(product, lama, baru)]."""
    by_key = {}
    for p in Product.objects.only("id", "sku", "name"):
        by_key.setdefault(norm_code(p.sku), p)
    changes, same, missing, too_long, seen = [], 0, [], 0, set()
    for code, desc in pairs:
        p = by_key.get(norm_code(code))
        if p is None:
            missing.append(code)
            continue
        if p.pk in seen:
            continue
        seen.add(p.pk)
        if len(desc) > NAME_MAX:
            desc = desc[:NAME_MAX - 1].rstrip() + "…"
            too_long += 1
        if desc == p.name:
            same += 1
            continue
        changes.append((p, p.name, desc))
    return {"rows": len(pairs), "changes": changes, "same": same, "missing": missing, "too_long": too_long}


def apply(changes, user):
    with transaction.atomic():
        for p, old, new in changes:
            Product.objects.filter(pk=p.pk).update(name=new, updated_at=timezone.now())
        audit.log(user, "barang.deskripsi_massal", None,
                  data={"jumlah": len(changes), "contoh": [{"sku": p.sku, "lama": o, "baru": n} for p, o, n in changes[:20]]})
    return len(changes)
