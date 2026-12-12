"""Isi cetakan Excel FAKTUR (format Gissmatic). data = {number, sj_no, date, city, to_name, to_address, po, payment,
lines:[{qty, unit, sku, price, amount, discount}], extra:[(label, amount)], subtotal, tax_label, tax, total, gst_reg_no}
Baris berdiskon (v1.10.101): price/amount = harga asli, discount = ("DISCOUNT 10%", nilai minus) → baris sendiri di bawahnya."""
import copy
import io
from decimal import Decimal

import openpyxl
from openpyxl.styles import Alignment

from core.utils import long_date

# Cetakan v1.9.84 (file pemilik): Kepada E3, Alamat E4, NO. PO E5, PAYMENT E6, NO L2, SJ NO L3, tanggal L4,
# PAGE N7, barang baris 9–19, SUB TOTAL / (kosong) / GST / TOTAL baris 20–23, bank & tanda tangan 25–26.
FIRST, LAST = 9, 19
PRINT_AREA = "A1:N29"


def fit_text(cell, text, room=58):
    """Teks panjang (alamat) tidak dipotong: huruf dikecilkan agar tetap muat sampai sebelum kolom J."""
    cell.value = text or None
    if text and len(text) > room:
        f = copy.copy(cell.font)
        f.sz = max(7, round((f.sz or 11) * room / len(text), 1))
        cell.font = f


def _num(v):
    return float(Decimal(v).quantize(Decimal("0.01")))


def build(template_path, data):
    from core.money import symbol
    sym = symbol(data.get("currency"))          # S$ (lokal) / € (pelanggan overseas)
    wb = openpyxl.load_workbook(template_path)
    tpl = wb.worksheets[0]
    fmt = tpl["K9"].number_format
    for r in range(FIRST + 1, LAST + 1):          # gaya baris barang seragam dengan baris pertama
        for col in "ABEJKMN":
            s, d = tpl[f"{col}{FIRST}"], tpl[f"{col}{r}"]
            d.font, d.alignment = copy.copy(s.font), copy.copy(s.alignment)
    rows = []
    for l in data["lines"]:
        rows.append(("item", l))
        if l.get("discount"):                     # baris DISKON tepat di bawah barangnya (v1.10.101)
            rows.append(("extra", l["discount"]))
    rows += [("extra", e) for e in data.get("extra", [])]
    cap = LAST - FIRST + 1
    pages = [rows[i:i + cap] for i in range(0, len(rows), cap)] or [[]]
    sheets = [tpl] + [wb.copy_worksheet(tpl) for _ in pages[1:]]
    for i, (ws, items) in enumerate(zip(sheets, pages), 1):
        last = i == len(pages)
        ws.title = f"Invoice p{i}" if len(pages) > 1 else "INVOICE"
        ws.page_setup.paperSize, ws.page_setup.orientation = tpl.page_setup.paperSize, tpl.page_setup.orientation
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = tpl.page_setup.fitToWidth, tpl.page_setup.fitToHeight
        ws.sheet_properties.pageSetUpPr = copy.copy(tpl.sheet_properties.pageSetUpPr)
        ws.page_margins = copy.copy(tpl.page_margins)
        ws.print_area = PRINT_AREA
        ws["N7"] = f"PAGE {i} OF {len(pages)}"; ws["N7"].alignment = Alignment(horizontal="right")
        fit_text(ws["E3"], (data["to_name"] or "").upper())
        fit_text(ws["E4"], " ".join((data.get("to_address") or "").split()))
        ws["E5"] = data.get("po") or None
        ws["E6"] = data.get("payment") or None
        ws["L2"] = data["number"]; ws["L3"] = data.get("sj_no") or "-"
        ws["J4"] = f"{data['city']},"
        d = data["date"]; ws["L4"] = long_date(d)
        for r in range(FIRST, LAST + 1):
            ws[f"K{r}"].number_format = fmt; ws[f"N{r}"].number_format = fmt
            ws[f"J{r}"] = None; ws[f"M{r}"] = None
        for r, (kind, it) in zip(range(FIRST, LAST + 1), items):
            if kind == "item":
                q = float(it["qty"]); ws[f"A{r}"] = int(q) if q == int(q) else q
                ws[f"B{r}"] = (it.get("unit") or "PC").upper()
                ws[f"E{r}"] = it["sku"]
                ws[f"J{r}"] = sym; ws[f"K{r}"] = _num(it["price"])
            else:
                ws[f"E{r}"] = it[0]
            ws[f"M{r}"] = sym; ws[f"N{r}"] = _num(it["amount"] if kind == "item" else it[1])
        taxed = data.get("tax") is not None
        ws["J1"] = "TAX INVOICE" if taxed else "INVOICE"          # IRAS: invoice ber-GST wajib berjudul "Tax Invoice"
        ws["B27"] = f"  GST Reg. No.  :  {data['gst_reg_no']}" if taxed and data.get("gst_reg_no") else None
        ws["B27"].font = copy.copy(ws["B26"].font)
        labels = {"J20": "SUB TOTAL", "J21": None, "J22": data.get("tax_label") if taxed else None, "J23": "TOTAL"}
        vals = {"N20": data["subtotal"], "N21": None, "N22": data.get("tax"), "N23": data["total"]}
        for k, v in labels.items():
            ws[k] = v if last else None
        for k, v in vals.items():
            ws[k] = (_num(v) if v is not None else None) if last else None
            ws[k].number_format = fmt
            ws["M" + k[1:]] = sym if (last and v is not None) else None
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ dari data ERP

def tax_fields(sale, tax_amount):
    """Label & nilai GST di cetakan Excel: {tax_label, tax, gst_reg_no}; tanpa GST → tax None."""
    from core.models import CompanySetting
    taxed = bool(sale.tax_enabled and tax_amount)
    return {"tax_label": f"{sale.tax_name or 'GST'} {sale.tax_rate.normalize():f}%" if taxed else None,
            "tax": tax_amount if taxed else None, "gst_reg_no": CompanySetting.get().gst_reg_no,
            "currency": sale.currency}


def line_data(l):
    """Baris faktur dari baris penjualan: harga asli + baris DISCOUNT bila ada (dulu diskon masuk ke harga satuan)."""
    from delivery.sj_excel import _unit, discount_row
    return {"qty": l.qty, "unit": _unit(l.unit), "sku": l.product_sku, "price": l.unit_price,
            "amount": l.gross_amount, "discount": discount_row(l)}


def from_invoice(inv):
    from pathlib import Path

    from django.conf import settings

    from delivery.sj_excel import city_of, payment_text
    from .services import invoice_lines
    sale = inv.sale
    sjs = ([inv.delivery.number] if inv.delivery else      # invoice per surat jalan (v1.10.61): NO = nomor SJ itu
           list(sale.deliveries.filter(is_void=False).order_by("date", "id").values_list("number", flat=True)))
    lines = []
    from core.sets import merged
    for l in merged(invoice_lines(sale, inv.delivery), "product_sku", "product_name"):     # barang 1 set = 1 baris (v1.10.56)
        lines.append(line_data(l))
    extra = [("FREIGHT", inv.shipping_cost)] if inv.shipping_cost else []
    data = {"number": sjs[0] if sjs else inv.number, "sj_no": ", ".join(sjs)[:40] or "-", "date": inv.invoice_date,
            "city": city_of(sale.warehouse), "to_name": sale.customer_name, "to_address": sale.customer_address,
            "po": sale.customer_po, "payment": payment_text(sale), "lines": lines, "extra": extra,
            "subtotal": inv.taxable_amount,
            "total": inv.total, **tax_fields(sale, inv.tax_amount)}
    return build(Path(settings.BASE_DIR) / "core" / "xlsx" / "faktur.xlsx", data)
