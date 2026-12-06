"""Baca Excel order & kedatangan format "DEL ORDER" (sheet ORDER / MJ).

Format ORDER (kolom relatif terhadap kolom TIPE):
  [grup] NO PO | NO | TIPE | QTY ORD | QTY DTG | DEL. DATE | SURAT JALAN | BOOKINGAN
  - Sesudah SURAT JALAN boleh ada beberapa kolom QTY (pembagian qty datang) dan BOOKINGAN (format lama, per gudang):
    semuanya dibaca, qty dijumlahkan, teks booking digabung; barang masuk ke SATU gudang penerima yang dipilih.
  - Angka di kolom paling kiri = awal grup order baru. Teks NO PO = judul/catatan grup.
  - Baris dengan QTY ORD negatif/kosong = kedatangan lanjutan (partial) dari baris order sebelumnya dengan tipe sama.
  - Kedatangan hanya dicatat bila QTY DTG > 0 dan DEL. DATE berisi tanggal.
Format MJ: NO | TIPE | QTY | UOM | DATE | SURAT JALAN | U/ CUSTOMER | SUPP | NOTE
"""
import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from core.exceptions import BusinessError
from core.money import round_qty

from . import services
from .models import PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine

MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MEI": 5, "MAY": 5, "JUN": 6, "JUL": 7, "AGU": 8, "AGS": 8,
          "AUG": 8, "SEP": 9, "OKT": 10, "OCT": 10, "NOV": 11, "NOP": 11, "DES": 12, "DEC": 12}


def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip().replace(",", ".")
    try:
        return Decimal(s) if s else None
    except InvalidOperation:
        return None


def _txt(v):
    if v is None:
        return ""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%d-%m-%Y")
    return " ".join(str(v).split())


def _date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return None


def guess_date(text):
    """'DRAFT INDENT FA - 27 OKT 2025' / 'SSS24JUL26-CP-S' / 'QTT29OCT2025FA' → tanggal (bila bisa)."""
    m = re.search(r"(\d{1,2})\s*([A-Za-z]{3})[A-Za-z]*\s*(\d{4}|\d{2})(?!\d)", text or "")
    if not m:
        n = re.search(r"(?<!\d)(\d{2})(\d{2})(20\d{2})(?!\d)", text or "")   # GIS11092025 → 11-09-2025
        if n:
            try:
                return dt.date(int(n.group(3)), int(n.group(2)), int(n.group(1)))
            except ValueError:
                return None
        return None
    mon = MONTHS.get(m.group(2).upper()[:3])
    if not mon:
        return None
    y = int(m.group(3))
    y = y + 2000 if y < 100 else y
    try:
        return dt.date(y, mon, int(m.group(1)))
    except ValueError:
        return None


def _find_header(rows):
    for idx, r in enumerate(rows[:8]):
        texts = [_txt(c).upper() for c in r]
        if "TIPE" in texts:
            return idx, texts
    return None, None


def parse_sheet(ws):
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    hidx, texts = _find_header(rows)
    if hidx is None:
        return None
    t = texts.index("TIPE")
    width = max(len(r) for r in rows) if rows else 0
    for r in rows:
        r.extend([None] * (width + 12 - len(r)))
    label = re.sub(r"\s*20\d\d\s*$", "", ws.title.strip()).strip() or ws.title
    is_order = any("BOOKING" in x for x in texts) or "NO PO" in texts
    if is_order and "SURAT JALAN" in texts and texts.index("SURAT JALAN") == t + 4:
        after = list(enumerate(texts))[t + 5:]
        cols = {"qty": [i for i, x in after if x == "QTY"], "book": [i for i, x in after if "BOOKING" in x]}
        return {"kind": "order", "name": ws.title, "label": label,
                "groups": _parse_order(rows[hidx + 1:], t, hidx + 2, cols)}
    if "SURAT JALAN" in texts and "SUPP" in " ".join(texts):
        cols = {k: (texts.index(k) if k in texts else None) for k in ["QTY", "UOM", "DATE", "SURAT JALAN", "NOTE"]}
        cols["CUST"] = next((i for i, x in enumerate(texts) if "CUSTOMER" in x), None)
        cols["SUPP"] = next((i for i, x in enumerate(texts) if x.startswith("SUPP")), None)
        return {"kind": "mj", "name": ws.title, "label": label, "rows": _parse_mj(rows[hidx + 1:], t, cols, hidx + 2)}
    return None


def _parse_order(rows, t, first_rowno, cols):
    """cols: kolom sesudah SURAT JALAN — "qty" (pembagian qty datang) dan "book" (teks bookingan)."""
    groups, g = [], None
    for i, r in enumerate(rows):
        rowno = first_rowno + i
        a, b = r[t - 3] if t >= 3 else None, r[t - 2] if t >= 2 else None
        if isinstance(a, (int, float)) and not isinstance(a, bool):
            g = {"no": int(a), "texts": [], "rows": [], "rowno": rowno}
            groups.append(g)
        if g is None:
            g = {"no": 0, "texts": [], "rows": [], "rowno": rowno}
            groups.append(g)
        bt = _txt(b)
        if bt and bt not in g["texts"]:
            g["texts"].append(bt)
        typ = _txt(r[t])
        qord = r[t + 1]
        if not typ or (qord is not None and _num(qord) is None):   # baris kosong / sub-judul
            continue
        g["rows"].append({
            "rowno": rowno, "line_no": _txt(r[t - 1]), "type": typ[:60], "qty_ord": _num(qord), "qty_dtg": _num(r[t + 2]),
            "date": _date(r[t + 3]), "date_text": _txt(r[t + 3]) if not _date(r[t + 3]) else "", "sj": _txt(r[t + 4]),
            "split": [_num(r[i]) for i in cols["qty"]],
            "booking": "; ".join(dict.fromkeys(x for x in (_txt(r[i]) for i in cols["book"]) if x)),
        })
    return [g for g in groups if g["rows"]]


def _parse_mj(rows, t, c, first_rowno):
    out = []
    for i, r in enumerate(rows):
        typ = _txt(r[t])
        qty = _num(r[c["QTY"]]) if c["QTY"] is not None else None
        if not typ or qty is None:
            continue
        g = lambda k: _txt(r[c[k]]) if c.get(k) is not None else ""  # noqa: E731
        out.append({"rowno": first_rowno + i, "type": typ[:60], "qty": qty,
                    "date": _date(r[c["DATE"]]) if c["DATE"] is not None else None,
                    "sj": g("SURAT JALAN"), "booking": g("CUST"), "supplier": g("SUPP"), "note": g("NOTE")})
    return out


def parse_workbook(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets, skipped = [], []
    try:
        for ws in wb.worksheets:
            s = parse_sheet(ws)
            (sheets.append(s) if s else skipped.append(ws.title))
    finally:
        wb.close()   # mode read_only menahan file terbuka (di Windows file tidak bisa dihapus)
    return sheets, skipped


class _Stats(dict):
    def __init__(self):
        super().__init__(po_new=0, lines_new=0, lines_existing=0, lines_cancelled=0, stock_lines=0,
                         stock_qty={}, history_lines=0, receipts_existing=0, warnings=[], stock_preview=[])

    def warn(self, sheet, rowno, msg):
        if len(self["warnings"]) < 200:
            self["warnings"].append(f"{sheet} baris {rowno}: {msg}")


def _receiver(st, user, cutoff, history_only, touched):
    """Pencatat baris barang masuk untuk impor Excel (dipakai impor DEL ORDER lengkap & khusus barang datang).
    → (add_receipt_line, is_history, rl_keys, products). Baris dengan kunci yang sudah ada dilewati (idempoten)."""
    from inventory.models import Product
    receipt_cache = {r.source_key: r for r in Receipt.objects.filter(source_key__isnull=False)}
    rl_keys = set(ReceiptLine.objects.filter(source_key__isnull=False).values_list("source_key", flat=True))
    products = {p.sku.upper(): p for p in Product.objects.all()}

    def get_receipt(key, date, sj, supplier, affects):
        r = receipt_cache.get(key)
        if r is None:
            r = Receipt.objects.create(
                number=services.DocumentSequence.next_number("BM", date), date=date, supplier=supplier[:60],
                supplier_doc=sj[:100], source=Receipt.EXCEL if affects else Receipt.HISTORY, source_key=key,
                created_by=user, notes="Impor Excel")
        receipt_cache[key] = r
        return r

    def is_history(date):
        return history_only or (cutoff is not None and date <= cutoff)

    def add_receipt_line(sheet, rowno, rkey, lkey, date, sj, supplier, type_code, qty, warehouse, booking, po_line, note="",
                         order=""):
        if lkey in rl_keys:
            st["receipts_existing"] += 1
            return
        rl_keys.add(lkey)
        affects = not is_history(date)
        r = get_receipt(rkey, date, sj, supplier, affects)
        if r.is_void:
            return
        product = products.get(type_code.upper())
        if product is None and affects:
            product = services.find_product(type_code, create=True, user=user)
            products[type_code.upper()] = product
        services._receipt_line(r, {"type_code": type_code, "qty": qty, "warehouse": warehouse, "booking": booking,
                                   "product": product,
                                   "notes": note, "po_line": po_line, "auto_match": False, "affects_stock": affects,
                                   "source_key": lkey}, user)
        if po_line:
            touched.add(po_line.pk)
        if affects:
            st["stock_lines"] += 1
            st["stock_qty"][warehouse.name] = st["stock_qty"].get(warehouse.name, 0) + qty
            if len(st["stock_preview"]) < 300:
                st["stock_preview"].append({"sheet": sheet, "row": rowno, "date": date, "sj": sj, "type": type_code,
                                            "qty": qty, "wh": warehouse.name, "booking": booking, "order": order})
        else:
            st["history_lines"] += 1

    return add_receipt_line, is_history, rl_keys, products


def _warehouse(warehouse, user):
    """Gudang penerima: yang dipilih, kalau kosong gudang bawaan pengguna."""
    wh = warehouse or services.default_warehouse(user)
    if wh is None:
        raise BusinessError("Belum ada gudang. Jalankan init_setup.")
    return wh


def _split_error(row, q):
    """Kolom pembagian QTY sesudah SURAT JALAN (bila ada & diisi) harus cocok dengan qty datang.
    → teks selisih, atau "" bila cocok. Kolom yang kosong dianggap sisanya."""
    filled = [x for x in row["split"] if x is not None]
    if not filled:
        return ""
    total = sum(filled)
    if any(x < 0 for x in filled) or total > q or (len(filled) == len(row["split"]) and total != q):
        return f"jumlah kolom QTY sesudah SURAT JALAN {total.normalize():f} ≠ datang {q.normalize():f}"
    return ""


@transaction.atomic
def import_arrivals(path, user, cutoff=None, default_sj="", dry_run=True, warehouse=None):
    """Impor KHUSUS BARANG DATANG (v1.10.100): file berformat sheet ORDER yang hanya berisi barang datang.

    Tidak membuat order. Qty datang = QTY DTG, bila kosong QTY ORD. Tiap barang dicocokkan ke baris order terbuka
    bertipe sama (yang paling lama dulu; qty dibagi bila melewati sisa satu baris order); sisanya masuk stok tanpa order
    dengan peringatan. Surat jalan = kolom SURAT JALAN, bila kosong `default_sj`. Idempoten per tanggal+SJ+tipe+qty.
    Semua barang masuk ke satu gudang penerima (`warehouse`, bawaan: gudang pengguna).
    """
    sheets, skipped_sheets = parse_workbook(path)
    w = _warehouse(warehouse, user)
    st = _Stats()
    st["mode"] = "arrival"
    st["sheets"] = [s["name"] for s in sheets if s["kind"] == "order"]
    st["skipped_sheets"] = skipped_sheets + [s["name"] for s in sheets if s["kind"] != "order"]
    st["unmatched_lines"] = 0
    touched = set()
    add_receipt_line, is_history, rl_keys, _ = _receiver(st, user, cutoff, False, touched)
    default_sj = " ".join((default_sj or "").split())
    open_lines, left = {}, {}       # tipe → baris order terbuka (terlama dulu); id baris → sisa yang belum dialokasikan

    def candidates(type_code):
        k = type_code.upper()
        if k not in open_lines:
            qs = PurchaseOrderLine.objects.filter(type_code__iexact=type_code, is_cancelled=False)
            open_lines[k] = [pl for pl in qs.select_related("po").order_by("po__order_date", "po_id", "line_no", "id")
                             if pl.outstanding > 0]
            for pl in open_lines[k]:
                left[pl.pk] = pl.outstanding
        return open_lines[k]

    def allocate(type_code, qty):
        """→ [(baris order | None, qty)]: isi sisa order terlama dulu; kelebihan → tanpa order."""
        out = []
        for pl in candidates(type_code):
            if qty <= 0:
                break
            take = min(qty, left[pl.pk])
            if take > 0:
                left[pl.pk] -= take
                qty -= take
                out.append((pl, take))
        if qty > 0:
            out.append((None, qty))
        return out

    def recorded_elsewhere(date, sj, type_code, warehouse, qty):
        """Kedatangan yang sama sudah tercatat lewat jalur lain (mis. unggah DEL ORDER lengkap / form Barang masuk)."""
        from django.db.models import Sum
        got = ReceiptLine.objects.filter(receipt__is_void=False, receipt__date=date,
                                         receipt__supplier_doc__iexact=sj, type_code__iexact=type_code,
                                         warehouse=warehouse).aggregate(s=Sum("qty"))["s"] or Decimal(0)
        # v1.10.110: baris yang baru dibuat unggahan ini tidak dihitung — dua baris bertipe sama dalam satu SJ
        # (mis. beda booking) sama-sama masuk, tidak lagi yang kedua dianggap "sudah tercatat".
        return got - mine.get((date, sj.lower(), type_code.upper(), warehouse.pk), Decimal(0)) >= qty

    occ, mine = {}, {}
    for s in sheets:
        if s["kind"] != "order":
            continue
        name = s["name"]
        for g in s["groups"]:
            for row in g["rows"]:
                q = row["qty_dtg"] if row["qty_dtg"] and row["qty_dtg"] > 0 else row["qty_ord"]
                typ = row["type"]
                if q is None or q <= 0:
                    continue
                if row["date"] is None:
                    st.warn(name, row["rowno"], f"{typ}: DEL. DATE kosong / bukan tanggal — dilewati.")
                    continue
                sj = row["sj"] or default_sj
                if not sj:
                    st.warn(name, row["rowno"], f"{typ}: nomor surat jalan kosong — isi kolom SURAT JALAN atau kotak No. surat jalan.")
                    continue
                err = _split_error(row, q)
                if err:
                    st.warn(name, row["rowno"], f"{typ}: {err} — dilewati, perbaiki lalu unggah ulang.")
                    continue
                base = f"DTG|{row['date']:%Y%m%d}|{sj}|{typ.upper()}|{q}"
                occ[base] = occ.get(base, 0) + 1
                rkey = f"DTG|{row['date']:%Y%m%d}|{sj}"[:255]
                lbase = f"{base}#{occ[base]}|WH"
                qty, book = round_qty(q), row["booking"]
                if f"{lbase}|1"[:255] in rl_keys:                 # baris ini sudah pernah diunggah
                    st["receipts_existing"] += 1
                    continue
                if recorded_elsewhere(row["date"], sj, typ, w, qty):
                    st["receipts_existing"] += 1
                    st.warn(name, row["rowno"], f"{typ} {qty.normalize():f} ke {w.name}: sudah tercatat di Barang Masuk "
                                                f"({row['date']:%d-%m-%Y}, {sj}) — dilewati.")
                    continue
                history = is_history(row["date"])
                mk = (row["date"], sj.lower(), typ.upper(), w.pk)
                mine[mk] = mine.get(mk, Decimal(0)) + qty
                for n, (pl, part) in enumerate(allocate(typ, qty), 1):
                    if pl is None and not history:
                        st["unmatched_lines"] += 1
                        st.warn(name, row["rowno"], f"{typ} {part.normalize():f} ke {w.name}: tidak ada order terbuka — "
                                                    "tetap masuk stok tanpa order.")
                    order = f"{pl.po.number} · sisa {left[pl.pk].normalize():f}" if pl is not None else ""
                    add_receipt_line(name, row["rowno"], rkey, f"{lbase}|{n}"[:255], row["date"], sj, s["label"], typ,
                                     part, w, book, pl, order=order)
    services.refresh_received(touched)
    if dry_run:
        transaction.set_rollback(True)
    else:
        from core import audit
        audit.log(user, "order.impor_barang_datang", None, data={k: v for k, v in st.items()
                                                                 if k not in ("warnings", "stock_preview")})
    return st


@transaction.atomic
def import_workbook(path, user, cutoff=None, warehouse=None, dry_run=True, history_only=False):
    """Impor order + kedatangan. Idempoten: baris yang sudah pernah diimpor dilewati.

    Kedatangan bertanggal <= cutoff (atau semua bila history_only) dicatat sebagai riwayat TANPA menambah stok.
    Semua kedatangan (sheet ORDER & MJ) masuk ke satu gudang penerima (`warehouse`, bawaan: gudang pengguna).
    """
    sheets, skipped_sheets = parse_workbook(path)
    wh = _warehouse(warehouse, user)
    st = _Stats()
    st["sheets"] = [s["name"] for s in sheets]
    st["skipped_sheets"] = skipped_sheets
    touched = set()
    pl_cache = {x.source_key: x for x in PurchaseOrderLine.objects.filter(source_key__isnull=False)}
    add_receipt_line, is_history, _, products = _receiver(st, user, cutoff, history_only, touched)

    for s in sheets:
        name = s["name"]
        if s["kind"] == "order":
            sheet_last = {}   # baris order terakhir per tipe di sheet ini (untuk kedatangan lanjutan di grup lain)
            for g in s["groups"]:
                title = g["texts"][0] if g["texts"] else f"{s['label']} grup {g['no']}"
                pkey = f"{name}|{g['no']}|{title}"[:255]
                po = PurchaseOrder.objects.filter(source_key=pkey).first()
                if po is None:
                    ref = next((x for x in g["texts"] if " " not in x.strip()), "")
                    odate = next((d for d in (guess_date(x) for x in g["texts"]) if d), None)
                    po = PurchaseOrder.objects.create(
                        number=services.DocumentSequence.next_number("PO", odate or timezone.localdate()),
                        supplier=s["label"][:60], reference=ref[:100], title=title[:200],
                        notes="; ".join(g["texts"][1:])[:2000], order_date=odate, source=PurchaseOrder.EXCEL,
                        source_key=pkey, created_by=user)
                    st["po_new"] += 1
                last_by_type, occ = {}, {}
                for row in g["rows"]:
                    q_ord, q_dtg = row["qty_ord"], row["qty_dtg"]
                    if q_ord is not None and q_ord > 0:
                        k = f"{pkey}|{row['line_no']}|{row['type']}"
                        occ[k] = occ.get(k, 0) + 1
                        lkey = f"{k}#{occ[k]}"[:255]
                        pl = pl_cache.get(lkey)
                        cancel_txt = next((x for x in (row["date_text"], row["booking"], row["sj"])
                                           if "CANCEL" in x.upper()), "")
                        if pl is None:
                            pl = services.add_po_line(po, {
                                "type_code": row["type"], "qty": q_ord, "line_no": _int(row["line_no"]),
                                "product": products.get(row["type"].upper()),
                                "booking": row["booking"],
                                "is_cancelled": bool(cancel_txt) and not (q_dtg and q_dtg > 0),
                                "cancel_reason": cancel_txt, "source_key": lkey})
                            pl_cache[lkey] = pl
                            st["lines_new"] += 1
                            st["lines_cancelled"] += 1 if pl.is_cancelled else 0
                        else:
                            st["lines_existing"] += 1
                        last_by_type[row["type"].upper()] = pl
                        sheet_last[row["type"].upper()] = pl
                    else:
                        pl = last_by_type.get(row["type"].upper()) or sheet_last.get(row["type"].upper())
                        if pl is None and not (q_dtg and q_dtg > 0):
                            continue
                    if not (q_dtg and q_dtg > 0):
                        continue
                    if row["date"] is None:
                        st.warn(name, row["rowno"], f"{row['type']} qty datang {q_dtg} tanpa tanggal — tidak dicatat.")
                        continue
                    err = _split_error(row, q_dtg)
                    if err and not is_history(row["date"]):   # riwayat tidak menambah stok: qty datang tetap dicatat
                        st.warn(name, row["rowno"], f"{row['type']}: {err} — dilewati, perbaiki lalu unggah ulang.")
                        continue
                    base = f"{(pl.source_key if pl else pkey)}|{row['date']:%Y%m%d}|{row['sj']}|{q_dtg}"
                    occ[base] = occ.get(base, 0) + 1
                    rkey = f"{name}|{row['date']:%Y%m%d}|{row['sj']}"[:255]
                    add_receipt_line(name, row["rowno"], rkey, f"{base}#{occ[base]}|WH"[:255], row["date"],
                                     row["sj"], s["label"], row["type"], round_qty(q_dtg), wh, row["booking"], pl)
        else:  # MJ
            occ = {}
            for row in s["rows"]:
                if row["date"] is None or row["qty"] <= 0:
                    st.warn(name, row["rowno"], f"{row['type']}: tanggal/qty tidak valid — dilewati.")
                    continue
                base = f"{name}|{row['date']:%Y%m%d}|{row['sj']}|{row['type']}|{row['qty']}"
                occ[base] = occ.get(base, 0) + 1
                rkey = f"{name}|{row['date']:%Y%m%d}|{row['sj']}"[:255]
                add_receipt_line(name, row["rowno"], rkey, f"{base}#{occ[base]}"[:255], row["date"], row["sj"],
                                 row["supplier"] or s["label"], row["type"], round_qty(row["qty"]), wh,
                                 row["booking"], None, note=row["note"])
    services.refresh_received(touched)
    st["stock_qty"] = {k: v for k, v in st["stock_qty"].items()}
    if dry_run:
        transaction.set_rollback(True)
    else:
        from core import audit
        audit.log(user, "order.impor_excel", None, data={k: v for k, v in st.items()
                                                         if k not in ("warnings", "stock_preview")})
    return st


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0
