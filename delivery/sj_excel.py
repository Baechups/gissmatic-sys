"""Isi cetakan Excel SURAT PENGANTAR (format Gissmatic) per halaman.
data = {number, date(dt.date), city, to_name, to_address, po, payment,
        lines: [{qty, unit, sku, sns:[...]}, ...]}"""
import copy
import io

import openpyxl
from openpyxl.styles import Alignment

BULAN = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September",
         "Oktober", "November", "Desember"]
# Cetakan v1.9.75: kepala baris 4–7 (Kepada, Alamat, NO. PO, PAYMENT), nomor L4, tanggal L6, halaman M9,
# barang baris 11–25 (B qty, C satuan, E type, F S/N), PERHATIAN 26, tanda tangan 27.
FIRST, LAST = 11, 25
FOOT_ROWS = ()
SN_PER_ROW, SN_PER_ROW_FOOT = 4, 1
PRINT_AREA = "A1:M32"
SN_INDENT = "         "     # lanjutan S/N rata dengan S/N pertama


def _qty(q):
    q = float(q)
    return int(q) if q == int(q) else q


def _rows_for_line(line, start_row):
    """Pecah satu barang menjadi baris cetak (baris pertama: qty+type+S/N, berikutnya: lanjutan S/N)."""
    sns = list(line.get("sns") or [])
    out, row, first = [], start_row, True
    while True:
        cap = SN_PER_ROW_FOOT if row in FOOT_ROWS else SN_PER_ROW
        chunk, sns = sns[:cap], sns[cap:]
        out.append({"first": first, "chunk": chunk, "more": bool(sns)})
        first, row = False, row + 1
        if not sns:
            return out


def paginate(lines):
    pages, cur, row = [], [], FIRST
    for ln in lines:
        need = _rows_for_line(ln, row)
        if row + len(need) - 1 > LAST and cur:          # tidak muat → halaman baru
            pages.append(cur); cur, row = [], FIRST
            need = _rows_for_line(ln, row)
        for part in need:
            if row > LAST:                                # barang dengan S/N sangat banyak: lanjut halaman berikut
                pages.append(cur); cur, row = [], FIRST
            cur.append((row, ln, part)); row += 1
    pages.append(cur)
    return pages


def build(template_path, data):
    wb = openpyxl.load_workbook(template_path)
    tpl = wb.worksheets[0]
    # Samakan gaya baris barang dengan baris pertama cetakan (rata & font sama di semua baris)
    for r in range(FIRST + 1, LAST + 1):
        for col in "BCEFG":
            src, dst = tpl[f"{col}{FIRST}"], tpl[f"{col}{r}"]
            dst.font, dst.alignment = copy.copy(src.font), copy.copy(src.alignment)
    pages = paginate(data["lines"])
    sheets = [tpl] + [wb.copy_worksheet(tpl) for _ in pages[1:]]
    for i, (ws, rows) in enumerate(zip(sheets, pages), 1):
        ws.title = f"SJ hal {i}" if len(pages) > 1 else "SURAT_JALAN"
        # salinan sheet tidak membawa pengaturan cetak → samakan dengan cetakan
        ws.page_setup.paperSize, ws.page_setup.orientation = tpl.page_setup.paperSize, tpl.page_setup.orientation
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = tpl.page_setup.fitToWidth, tpl.page_setup.fitToHeight
        ws.sheet_properties.pageSetUpPr = copy.copy(tpl.sheet_properties.pageSetUpPr)
        ws.page_margins = copy.copy(tpl.page_margins)
        ws.print_area = PRINT_AREA
        ws["M9"] = f"PAGE {i} OF {len(pages)}"
        ws["M9"].alignment = Alignment(horizontal="right")
        ws["E4"] = (data["to_name"] or "").upper()
        from invoicing.faktur_excel import fit_text
        fit_text(ws["E5"], " ".join((data.get("to_address") or "").split()), room=62)
        ws["E6"] = data.get("po") or None
        ws["E7"] = data.get("payment") or None
        ws["L4"] = data["number"]
        ws["K6"] = f"   {data['city']},"
        d = data["date"]
        ws["L6"] = f"{d.day} {BULAN[d.month]} {d.year}"
        for row, ln, part in rows:
            if part["first"]:
                ws[f"B{row}"] = _qty(ln["qty"])
                ws[f"C{row}"] = (ln.get("unit") or "PC").upper()
                ws[f"E{row}"] = ln["sku"]
                if part["chunk"]:
                    ws[f"F{row}"] = "S/N : " + " ; ".join(part["chunk"]) + (" ;" if part["more"] else "")
            else:
                ws[f"F{row}"] = SN_INDENT + " ; ".join(part["chunk"]) + (" ;" if part["more"] else "")
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ dari data ERP

def _unit(u):
    u = (u or "").strip()
    return "PC" if u.lower() in ("", "pcs", "pc", "unit") else u.upper()


def payment_text(sale):
    """'30 DAYS' dari invoice (jatuh tempo − tanggal invoice) atau termin pelanggan."""
    from django.core.exceptions import ObjectDoesNotExist
    try:
        inv = sale.invoice
        days = (inv.due_date - inv.invoice_date).days
    except ObjectDoesNotExist:
        days = sale.customer.payment_terms_days
    return f"{days} DAYS" if days else ""


def discount_row(line):
    """Baris DISKON di faktur Excel (v1.10.101): (label, nilai minus), atau None bila baris tanpa diskon.
    Diskon nominal → "DISKON"; diskon persen → "DISKON 10%"."""
    if not line.discount_amount:
        return None
    if line.discount_fixed:
        return "DISKON", -line.discount_amount
    pct = f"{line.discount_percent.normalize():f}".replace(".", ",")
    return f"DISKON {pct}%", -line.discount_amount


def city_of(warehouse):
    """Kota di kepala surat: kota perusahaan (Pengaturan Perusahaan)."""
    from core.models import CompanySetting
    return CompanySetting.get().quotation_city


def from_delivery(d):
    from pathlib import Path

    from django.conf import settings
    sale = d.sale
    data = {"number": d.number, "date": d.date, "city": city_of(d.warehouse), "to_name": d.ship_to_name,
            "to_address": d.ship_to_address, "po": d.customer_po or sale.customer_po, "payment": payment_text(sale),
            "lines": [{"qty": l.qty, "unit": _unit(l.unit), "sku": l.product_sku,
                       "sns": [s.strip() for s in l.serial_numbers.splitlines() if s.strip() and s.strip() not in ("-", "–", "—")]} for l in d.lines.all()]}
    return build(Path(settings.BASE_DIR) / "core" / "xlsx" / "surat_jalan.xlsx", data)
