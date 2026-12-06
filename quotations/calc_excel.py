"""Excel kalkulasi penawaran komponen (v1.10.86) — internal, untuk nego: harga dasar, level, FP, ongkir/pc, @Price.

Kolom Total = rumus Qty × @Price, jadi saat nego cukup ubah @Price. Isi baris apa adanya (komponen barang 1 set ikut,
harga 0) — beda dengan dokumen pelanggan yang menggabungkan set & membagi ongkir header ke harga barang.
"""
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from core.models import CompanySetting
from pricing import levels

COLS = ["No", "Type", "Description", "Qty", "UOM", "Harga dasar", "Mata uang", "Level", "FP", "Ongkir/pc",
        "@Price", "Total", "Stock"]


def _pick(line_value, header_value):
    return line_value if line_value is not None else header_value


def line_level(q, l, step):
    """→ (label level, FP) baris; kosong bila baris tanpa harga dasar."""
    if l.list_price is None:
        return "", None
    lvl = _pick(l.price_level, q.price_level)
    if lvl == 0:
        return "Manual", float(l.price_factor or q.price_factor or 0)
    minus, up = _pick(l.price_minus, q.price_minus), _pick(l.price_up, q.price_up)
    return levels.label(lvl or 1, minus, up), float(levels.level_factor(lvl or 1, minus or 0, step, up or 0))


def workbook(q):
    wb = Workbook()
    ws = wb.active
    ws.title = "Kalkulasi"
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    bold = Font(bold=True)
    rp = "#,##0"
    ws.append([f"{q.number} — {q.customer_name}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([" · ".join(x for x in (f"Attn: {q.attn}" if q.attn else "", f"{q.date:%d-%m-%Y}",
                                      f"Sales: {q.sales_code}" if q.sales_code else "") if x)])
    ws.append([" · ".join(x for x in (f"Kurs EUR: {q.eur_rate:,.0f}".replace(",", ".") if q.eur_rate else "",
                                      f"default {levels.label(q.price_level, q.price_minus, q.price_up)}"
                                      if q.price_level is not None else "") if x)])
    ws.append([])
    ws.append(COLS)
    for c in ws[ws.max_row]:
        c.font, c.fill, c.border = bold, PatternFill("solid", fgColor="A8DBE6"), box
    first = ws.max_row + 1
    step = CompanySetting.get().price_level_step
    no = 0
    for l in q.lines.all():
        part = l.parent_id is not None
        if not part:
            no += 1
        level, fp = line_level(q, l, step)
        r = ws.max_row + 1
        ws.append(["" if part else no, ("   └ " if part else "") + l.type_code, l.description, float(l.qty), l.uom,
                   float(l.list_price) if l.list_price is not None else None, l.list_currency or "", level, fp,
                   float(l.ship_per_unit or 0), float(l.unit_price), f"=D{r}*K{r}", l.stock_note])
        for c in ws[r]:
            c.border = box
        for col in (6, 10, 11, 12):
            ws.cell(r, col).number_format = rp
        ws.cell(r, 9).number_format = "0.0000"
    last = ws.max_row
    total = f"=SUM(L{first}:L{last})"
    if q.shipping_cost:
        ws.append([""] * 10 + ["Subtotal", total])
        ws.append([""] * 10 + ["Ongkos kirim", float(q.shipping_cost)])
        total = f"=L{ws.max_row - 1}+L{ws.max_row}"
        for row in (ws.max_row - 1, ws.max_row):
            ws.cell(row, 12).number_format = rp
    ws.append([""] * 10 + ["TOTAL", total])
    ws.cell(ws.max_row, 11).font = ws.cell(ws.max_row, 12).font = bold
    ws.cell(ws.max_row, 12).number_format = rp
    for col, w in zip("ABCDEFGHIJKLM", (5, 22, 50, 7, 7, 13, 9, 12, 8, 11, 14, 15, 20)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=first, max_row=last):
        row[2].alignment = Alignment(wrap_text=True, vertical="top")
    return wb
