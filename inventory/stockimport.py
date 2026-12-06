"""Impor stok awal dari Excel/CSV lewat web.

Kolom dikenali dari baris judul (tidak peka huruf besar):
- SKU      : sku / order no / order number / type / kode / mlfb / part number / article number
- Nama     : nama / nama barang / description / deskripsi / desc
- Stok     : stok / stock / qty / quantity / qty total / stok akhir / saldo
- Satuan   : satuan / unit / uom                         (opsional, default pcs)
- Kategori : kategori / category / grup / merek / brand  (opsional)

SKU dobel digabung (stok dijumlahkan). Barang yang sudah punya riwayat stok di
gudang tujuan tidak ditimpa (dilaporkan sebagai "dilewati").
"""
import csv
import io
from decimal import Decimal, InvalidOperation

from django.db import transaction

from core import audit

from .models import Category, Product, StockMovement
from .services import ensure_levels, record_opening

SKU_KEYS = ["sku", "order no", "order no.", "order number", "type", "kode", "kode barang",
            "mlfb", "part number", "article number", "article no.", "no barang"]
NAME_KEYS = ["nama", "nama barang", "description", "deskripsi", "desc", "product description"]
QTY_KEYS = ["stok", "stock", "qty", "quantity", "qty total", "qty stock available",
            "stok akhir", "saldo", "jumlah"]
UNIT_KEYS = ["satuan", "unit", "uom"]
CAT_KEYS = ["kategori", "category", "grup", "group", "merek", "brand"]


def _rows(path, name):
    low = name.lower()
    if low.endswith(".csv"):
        raw = open(path, "rb").read()
        text = raw.decode("utf-8-sig", "replace")
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t") if text.strip() else csv.excel
        for r in csv.reader(io.StringIO(text), dialect):
            yield [("" if c is None else str(c)) for c in r]
        return
    if low.endswith(".xls"):
        import xlrd
        wb = xlrd.open_workbook(path)
        ws = wb.sheet_by_index(0)
        for i in range(ws.nrows):
            yield ["" if v is None else str(v) for v in ws.row_values(i)]
        return
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    try:
        for r in ws.iter_rows(values_only=True):
            yield ["" if v is None else str(v) for v in r]
    finally:
        wb.close()   # mode read_only menahan file terbuka (di Windows file tidak bisa dihapus)


def _to_qty(v):
    s = str(v).strip().replace(".", "").replace(",", ".") if ("," in str(v) and "." in str(v)) else str(v).strip()
    # Jika hanya ada koma sebagai desimal
    if "," in str(v) and "." not in str(v):
        s = str(v).strip().replace(",", ".")
    try:
        return Decimal(s or "0").quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def parse(path, name):
    """→ (rows, warnings). rows: list dict {sku, nama, kategori, satuan, stok}."""
    si = ni = qi = ui = ci = None
    agg = {}
    order = []
    warnings = []
    for cells in _rows(path, name):
        vals = [str(c).strip() for c in cells]
        if si is None:
            low = [c.lower() for c in vals]

            def find(keys):
                for k in keys:
                    if k in low:
                        return low.index(k)
                return None
            s, q = find(SKU_KEYS), find(QTY_KEYS)
            if s is not None and q is not None:
                si, qi = s, q
                ni, ui, ci = find(NAME_KEYS), find(UNIT_KEYS), find(CAT_KEYS)
            continue
        sku = (vals[si] if si < len(vals) else "").strip()
        if not sku:
            continue
        import re
        sku = re.sub(r"\s+", " ", sku).strip()
        sku = re.sub(r"\s*\([^)]*\)\s*$", "", sku).strip()  # buang catatan (PACK) di akhir
        if not sku or len(sku) > 60:
            continue
        qty = _to_qty(vals[qi]) if qi < len(vals) else Decimal(0)
        if qty is None:
            warnings.append(f"Stok bukan angka untuk {sku} — dianggap 0.")
            qty = Decimal(0)
        if qty < 0:
            qty = Decimal(0)
        nama = (vals[ni].strip() if ni is not None and ni < len(vals) else "") or sku
        satuan = (vals[ui].strip().lower() if ui is not None and ui < len(vals) else "") or "pcs"
        kat = (vals[ci].strip() if ci is not None and ci < len(vals) else "")
        key = sku.upper()
        if key in agg:
            agg[key]["stok"] += qty
        else:
            agg[key] = {"sku": sku, "nama": nama[:500], "kategori": kat[:100],
                        "satuan": satuan[:20], "stok": qty}
            order.append(key)
    if si is None:
        warnings.append("Tidak menemukan baris judul berisi kolom SKU (Order No./Type) dan Stok (Qty/Stock).")
    return [agg[k] for k in order], warnings


def plan(rows, warehouse):
    """Ringkasan sebelum simpan (tanpa menulis)."""
    skus = [r["sku"].upper() for r in rows]
    existing = set(s.upper() for s in Product.objects.filter(sku__in=[r["sku"] for r in rows])
                   .values_list("sku", flat=True))
    # barang yang sudah punya riwayat stok di gudang ini
    has_mv = set(s.upper() for s in StockMovement.objects.filter(
        warehouse=warehouse, product__sku__in=[r["sku"] for r in rows])
        .values_list("product__sku", flat=True))
    new = sum(1 for s in skus if s not in existing)
    will_stock = [r for r in rows if r["stok"] > 0 and r["sku"].upper() not in has_mv]
    skip_stock = [r for r in rows if r["stok"] > 0 and r["sku"].upper() in has_mv]
    return {
        "rows": len(rows),
        "new": new,
        "existing": len(rows) - new,
        "stock_lines": len(will_stock),
        "total_qty": sum(r["stok"] for r in will_stock),
        "skipped": skip_stock,
        "preview": will_stock[:200],
    }


@transaction.atomic
def apply(rows, warehouse, user, reason="Impor stok awal"):
    stats = {"baru": 0, "sudah_ada": 0, "stok_dicatat": 0, "stok_dilewati": 0}
    cats = {}
    for r in rows:
        cat = None
        if r["kategori"]:
            cat = cats.get(r["kategori"])
            if cat is None:
                cat, _ = Category.objects.get_or_create(name=r["kategori"])
                cats[r["kategori"]] = cat
        p = Product.objects.filter(sku__iexact=r["sku"]).first()
        if p is None:
            p = Product.objects.create(sku=r["sku"], name=r["nama"], category=cat,
                                       unit=r["satuan"])
            stats["baru"] += 1
        else:
            stats["sudah_ada"] += 1
        ensure_levels(p)
        if r["stok"] > 0:
            if StockMovement.objects.filter(product=p, warehouse=warehouse).exists():
                stats["stok_dilewati"] += 1
            else:
                record_opening(p, warehouse, r["stok"], user, reason)
                stats["stok_dicatat"] += 1
    audit.log(user, "stok.impor_web", None, object_type="inventory.import",
              data={"gudang": warehouse.code, **{k: str(v) for k, v in stats.items()}}, reason=reason)
    return stats


# ------------------------------------------------------------------ Update stok (ganti qty) dari Excel

def plan_update(rows, warehouse):
    """Pratinjau update stok: stok sekarang vs stok di file per SKU (tanpa menulis)."""
    from .models import StockLevel
    from django.db.models.functions import Upper
    products = {p.sku.upper(): p for p in Product.objects.annotate(u=Upper("sku"))
                .filter(u__in=[r["sku"].upper() for r in rows])}     # tanpa beda huruf besar/kecil
    current = dict(StockLevel.objects.filter(warehouse=warehouse, product__in=products.values())
                   .values_list("product_id", "qty"))
    changes, same, new = [], 0, 0
    for r in rows:
        p = products.get(r["sku"].upper())
        cur = current.get(p.pk, Decimal("0")) if p else Decimal("0")
        if p is None:
            new += 1
        if p is not None and cur == r["stok"]:
            same += 1
            continue
        if p is None and not r["stok"]:
            continue
        changes.append({"sku": p.sku if p else r["sku"], "nama": p.name if p else r["nama"], "cur": cur,
                        "new": r["stok"], "diff": r["stok"] - cur, "is_new": p is None})
    return {"rows": len(rows), "same": same, "new": new, "changes": changes, "preview": changes[:300]}


@transaction.atomic
def apply_update(rows, warehouse, user, snapshot, reason=""):
    """Ganti qty sesuai file. snapshot: {SKU: qty saat pratinjau} → baris yang stoknya berubah sejak pratinjau dilewati.
    SKU baru dibuat di katalog. → (diubah, dilewati[list], barang_baru)"""
    from .services import set_counts
    cats, changes, created = {}, [], 0
    for r in rows:
        key = r["sku"].upper()
        if key not in snapshot:
            continue
        p = Product.objects.filter(sku__iexact=r["sku"]).first()
        if p is None:
            cat = None
            if r["kategori"]:
                cat = cats.get(r["kategori"])
                if cat is None:
                    cat, _ = Category.objects.get_or_create(name=r["kategori"])
                    cats[r["kategori"]] = cat
            p = Product.objects.create(sku=r["sku"], name=r["nama"], category=cat,
                                       unit=r["satuan"])
            created += 1
        ensure_levels(p)
        changes.append((p, warehouse, Decimal(snapshot[key]), r["stok"]))
    done, skipped = set_counts(user, changes, reason or f"Update stok dari Excel ({warehouse.name})")
    return done, skipped, created
