"""Rekap Penawaran (v1.10.103, menu Penjualan → Rekap Penawaran): barang apa saja yang ditawarkan dalam satu
rentang tanggal — bahan gudang menentukan stok. Tanpa harga. Tampilan: per pelanggan (v1.10.104) dan per barang.

Aturan:
- penawaran barang + material penawaran project; baris jasa tidak ikut;
- penawaran yang direvisi dihitung sekali: dari penawaran dalam rentang tanggal diambil satu per angka urut
  (seq) — yang sudah Disetujui/jadi penjualan, selain itu revisi tertinggi — baru dibatasi cabang;
- tanda stok kurang = stok < qty Belum (Disetujui sudah memotong stok lewat penjualannya);
- status dikelompokkan: Disetujui · Belum (Draft + Terkirim) · Ditolak;
- komponen barang 1 set adalah baris biasa → ikut dihitung per type-nya masing-masing."""
import io
from decimal import Decimal

from .models import Quotation, QuotationLine

ZERO = Decimal(0)
ACCEPTED, OPEN, REJECTED = "accepted", "open", "rejected"
GROUPS = [(ACCEPTED, "Disetujui"), (OPEN, "Belum"), (REJECTED, "Ditolak")]
LABEL = dict(GROUPS)


def group_of(status):
    """Status penawaran → kelompok rekap."""
    if status == Quotation.ACCEPTED:
        return ACCEPTED
    return REJECTED if status == Quotation.REJECTED else OPEN


def latest_revisions(qs):
    """Satu pk per angka urut dari penawaran di qs: revisi yang sudah Disetujui / jadi penjualan menang (pesanannya
    nyata walau sesudahnya dibuat revisi draft); selain itu revisi tertinggi."""
    best = {}
    for pk, seq, rev, status, sale_id in qs.order_by().values_list("pk", "seq", "rev", "status", "sale_id"):
        key = seq
        rank = (status == Quotation.ACCEPTED or sale_id is not None, rev, pk)
        if key not in best or rank > best[key]:
            best[key] = rank
    return [rank[2] for rank in best.values()]


UNIT_ALIAS = {"PCS": "PC", "PCE": "PC", "PIECE": "PC", "PIECES": "PC",
              "MTR": "M", "MTRS": "M", "METER": "M", "METERS": "M", "METRE": "M"}


def unit_key(uom):
    """Satuan untuk dibandingkan: ejaan berbeda dari satuan yang sama (PC/PCS/pcs) dianggap satu."""
    u = (uom or "").strip().upper().rstrip(".")
    return UNIT_ALIAS.get(u, u)


def _stock(product_ids):
    """{product_id: {"total": qty, "parts": "A 3 · B 1"}} — stok gudang yang aktif saja."""
    from django.db.models import Sum

    from inventory.models import StockLevel
    out = {}
    rows = (StockLevel.objects.filter(product_id__in=product_ids, warehouse__is_active=True)
            .values("product_id", "warehouse__branch__code").annotate(q=Sum("qty")).order_by("warehouse__branch__code"))
    for r in rows:
        s = out.setdefault(r["product_id"], {"total": ZERO, "by": {}})
        s["total"] += r["q"] or ZERO
        code = r["warehouse__branch__code"] or "-"
        s["by"][code] = s["by"].get(code, ZERO) + (r["q"] or ZERO)
    return out


def build(qs, status="", q="", visible=None, type_code=""):
    """qs = penawaran yang sudah disaring tanggal (BELUM disaring cabang); visible = queryset yang boleh dilihat user
    (qs + batas cabang; None = semua). Revisi terakhir dipilih dari qs dulu, baru dibatasi cabang — revisi yang
    dibuat user cabang lain tetap menggantikan penawaran asalnya.
    → {"rows": rincian per baris penawaran, "items": rekap per type, "customers": rekap per pelanggan (v1.10.104:
    tiap pelanggan berisi type yang ditawarkan kepadanya), "n_quotes", "totals"}.
    status = kelompok (accepted/open/rejected) atau kosong; q = cari di nama pelanggan / type / nomor penawaran;
    type_code = tepat satu type (tautan dari tab Per barang)."""
    ids = latest_revisions(qs)
    if visible is not None:
        ids = list(visible.filter(pk__in=ids).values_list("pk", flat=True))
    # hanya kolom yang dipakai: baris penawaran tidak ikut memuat tanda tangan/stempel penawarannya
    lines = (QuotationLine.objects.filter(quotation_id__in=ids).exclude(section=QuotationLine.SERVICE)
             .order_by("quotation__date", "quotation__number", "position", "id")
             .values_list("quotation_id", "quotation__date", "quotation__number", "quotation__kind", "quotation__status",
                          "quotation__customer_name", "type_code", "qty", "uom", "product_id",
                          "quotation__customer_id", "quotation__customer__name"))
    needle = (q or "").strip().lower()
    only = " ".join((type_code or "").split()).upper()
    rows, items, quotes, custs = [], {}, set(), {}
    for (qid, date, number, kind, qstatus, customer, code, qty, uom, product_id, cust_id,
         cust_name) in lines.iterator(chunk_size=2000):
        grp = group_of(qstatus)
        if status and grp != status:
            continue
        code = " ".join((code or "").split())
        if only and code.upper() != only:
            continue
        if needle and needle not in code.lower() and needle not in (customer or "").lower() \
                and needle not in (cust_name or "").lower() and needle not in number.lower():
            continue
        uom = (uom or "").strip()
        rows.append({"date": date, "number": number, "pk": qid, "project": kind == Quotation.PROJECT,
                     "customer": customer, "type": code, "qty": qty, "uom": uom, "group": grp, "status": LABEL[grp]})
        quotes.add(qid)
        it = items.get(code.upper())
        if it is None:
            it = items[code.upper()] = {"type": code, "units": [], "offered": ZERO, ACCEPTED: ZERO, OPEN: ZERO,
                                        REJECTED: ZERO, "quotes": set(), "products": set()}
        if uom and unit_key(uom) not in [unit_key(u) for u in it["units"]]:
            it["units"].append(uom)
        it["offered"] += qty
        it[grp] += qty
        it["quotes"].add(qid)
        if product_id:
            it["products"].add(product_id)
        # per pelanggan (data pelanggan, bukan ejaan nama di surat) → per type
        cu = custs.get(cust_id)
        if cu is None:
            cu = custs[cust_id] = {"name": cust_name or customer or "-", "quotes": set(), "items": {},
                                   "offered": ZERO, ACCEPTED: ZERO, OPEN: ZERO, REJECTED: ZERO}
        cu["quotes"].add(qid)
        cu["offered"] += qty
        cu[grp] += qty
        ci = cu["items"].get(code.upper())
        if ci is None:
            ci = cu["items"][code.upper()] = {"type": code, "units": [], "offered": ZERO, ACCEPTED: ZERO, OPEN: ZERO,
                                              REJECTED: ZERO, "quotes": {}}
        if uom and unit_key(uom) not in [unit_key(u) for u in ci["units"]]:
            ci["units"].append(uom)
        ci["offered"] += qty
        ci[grp] += qty
        ci["quotes"][qid] = {"pk": qid, "number": number, "project": kind == Quotation.PROJECT}
    stock = _stock({p for it in items.values() for p in it["products"]})
    out = []
    for it in items.values():
        found = [stock[p] for p in it["products"] if p in stock]
        if it["products"]:
            by = {}
            for st in found:
                for code, v in st["by"].items():
                    by[code] = by.get(code, ZERO) + v
            it["stock"] = sum((st["total"] for st in found), ZERO)
            it["stock_parts"] = " · ".join(f"{c} {_plain(v)}" for c, v in sorted(by.items()))
        else:
            it["stock"], it["stock_parts"] = None, ""        # barang di luar katalog: stok tidak diketahui
        it["n_quotes"] = len(it["quotes"])
        # yang masih mungkin jadi pesanan = Belum. Disetujui tidak dihitung lagi: stoknya sudah dipotong saat
        # penjualannya dikonfirmasi (ready) atau diurus lewat PO Indent.
        it["need"] = it[OPEN]
        it["uom"] = " / ".join(it["units"])
        it["mixed"] = len(it["units"]) > 1                   # satuan berbeda dijumlah apa adanya → jangan beri tanda kurang
        it["low"] = it["stock"] is not None and not it["mixed"] and it["stock"] < it["need"]
        out.append(it)
    out.sort(key=lambda x: (-x["offered"], x["type"].upper()))
    totals = {k: sum((x[k] for x in out), ZERO) for k in ("offered", ACCEPTED, OPEN, REJECTED)}
    customers = []
    for cu in custs.values():
        rows_c = []
        for key, ci in cu["items"].items():
            g = items[key]                                   # stok & tanda kurang = milik type itu (stok dipakai bersama)
            ci.update(uom=" / ".join(ci["units"]), quotes=list(ci["quotes"].values()), stock=g["stock"],
                      stock_parts=g["stock_parts"], low=g["low"], need=g["need"])
            rows_c.append(ci)
        rows_c.sort(key=lambda x: (-x["offered"], x["type"].upper()))
        customers.append({"name": cu["name"], "n_quotes": len(cu["quotes"]), "n_types": len(rows_c), "items": rows_c,
                          "offered": cu["offered"], ACCEPTED: cu[ACCEPTED], OPEN: cu[OPEN], REJECTED: cu[REJECTED]})
    customers.sort(key=lambda c: c["name"].casefold())
    return {"rows": rows, "items": out, "customers": customers, "n_quotes": len(quotes), "totals": totals}


def _plain(d):
    return str(d.quantize(Decimal(1))) if d == d.to_integral() else str(d.normalize())


def _num(d):
    if d is None:
        return None
    return int(d) if d == d.to_integral() else float(d)


def to_xlsx(data, period, filters, printed_by):
    """Excel 3 sheet: "Per pelanggan", "Per barang", "Rincian". filters = [(label, nilai)] yang dipakai."""
    import openpyxl
    from django.utils import timezone
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    head_fill, bold = PatternFill("solid", fgColor="DDEBE5"), Font(bold=True)

    def sheet(ws, title, headers, rows, widths):
        ws.append([title]); ws["A1"].font = Font(bold=True, size=13)
        ws.append([f"Periode: {period}"])
        info = " · ".join(f"{k}: {v}" for k, v in filters if v)
        ws.append([info or "Semua status, semua pelanggan"])
        ws.append([f"Dicetak {timezone.localtime():%d-%m-%Y %H:%M} oleh {printed_by}"])
        ws.append([])
        ws.append(headers)
        for c in ws[6]:
            c.font, c.fill, c.alignment = bold, head_fill, Alignment(horizontal="center", vertical="center")
        for r in rows:
            ws.append(r)
        for row in ws.iter_rows(min_row=7):
            for c in row:
                if c.data_type == "f":        # teks dari data ("=...") tidak boleh jadi rumus (sama dengan core/export.py)
                    c.data_type = "s"
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A7"

    ws0 = wb.active
    ws0.title = "Per pelanggan"
    sheet(ws0, "Rekap Penawaran — per pelanggan",
          ["Pelanggan", "Type", "Satuan", "Ditawarkan", "Disetujui", "Belum", "Ditolak", "No. penawaran", "Stok sekarang",
           "Stok per gudang"],
          [[c["name"], x["type"], x["uom"], _num(x["offered"]), _num(x[ACCEPTED]), _num(x[OPEN]), _num(x[REJECTED]),
            ", ".join(n["number"] for n in x["quotes"]), _num(x["stock"]), x["stock_parts"]]
           for c in data["customers"] for x in c["items"]],
          [38, 30, 9, 13, 12, 10, 10, 44, 15, 24])
    ws = wb.create_sheet("Per barang")
    sheet(ws, "Rekap Penawaran — per barang",
          ["Type", "Satuan", "Ditawarkan", "Disetujui", "Belum", "Ditolak", "Jml penawaran", "Stok sekarang", "Stok per gudang"],
          [[x["type"], x["uom"], _num(x["offered"]), _num(x[ACCEPTED]), _num(x[OPEN]), _num(x[REJECTED]), x["n_quotes"],
            _num(x["stock"]), x["stock_parts"]] for x in data["items"]],
          [30, 9, 13, 12, 10, 10, 14, 15, 24])
    ws2 = wb.create_sheet("Rincian")
    sheet(ws2, "Rekap Penawaran — rincian per penawaran",
          ["Tanggal", "No. penawaran", "Pelanggan", "Type", "Qty", "Satuan", "Status"],
          [[r["date"], r["number"], r["customer"], r["type"], _num(r["qty"]), r["uom"], r["status"]] for r in data["rows"]],
          [12, 26, 38, 30, 9, 9, 12])
    for row in ws2.iter_rows(min_row=7, min_col=1, max_col=1):
        row[0].number_format = "DD-MM-YYYY"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
