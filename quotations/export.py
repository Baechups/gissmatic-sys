"""Tarik data penawaran (sesuai filter daftar) ke Excel / PDF, dikelompokkan per hari."""
import io
from itertools import groupby

from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from core.utils import MONTHS, WEEKDAYS, parse_date

from . import followup



def _sgd(q):
    """Nilai penawaran dalam S$ (penawaran EUR × kursnya) — untuk total gabungan."""
    from core.money import to_sgd
    return to_sgd(q.subtotal, q.currency, q.sgd_rate)


def _tgl(d):
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month]} {d.year}"


def _filter_text(request, title):
    g = request.GET
    dfrom, dto = parse_date(g.get("date_from")), parse_date(g.get("date_to"))
    if dfrom and dto:
        period = f"{dfrom.day} {MONTHS[dfrom.month]} {dfrom.year}" if dfrom == dto else \
            f"{dfrom.day} {MONTHS[dfrom.month]} {dfrom.year} – {dto.day} {MONTHS[dto.month]} {dto.year}"
    elif dfrom:
        period = f"from {dfrom.day} {MONTHS[dfrom.month]} {dfrom.year}"
    elif dto:
        period = f"until {dto.day} {MONTHS[dto.month]} {dto.year}"
    else:
        period = "all dates"
    return period


def build(request, qs, title, filters):
    """filters: [(label, nilai)] untuk ditampilkan di kepala laporan."""
    rows = list(qs.order_by("-date", "-id"))
    followup.annotate(rows)
    days = []
    for d, items in groupby(rows, key=lambda x: x.date):
        items = list(items)
        days.append({"date": d, "label": _tgl(d), "rows": items, "n": len(items),
                     "total": sum((_sgd(x) for x in items), 0)})
    return {"title": title, "period": _filter_text(request, title), "filters": [f for f in filters if f[1]],
            "days": days, "n": len(rows), "total": sum((_sgd(x) for x in rows), 0),
            "printed_at": timezone.localtime(), "printed_by": request.user.get_full_name() or request.user.username}


def response(fmt, data, filename):
    if fmt == "pdf":
        from weasyprint import HTML

        from core.letterhead import letterhead
        html = render_to_string("quotations/export_pdf.html", {**data, **letterhead(for_pdf=True)})
        resp = HttpResponse(HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(), content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
        return resp
    return _xlsx(data, filename)


def _xlsx(data, filename):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Penawaran"
    ws.append([f"{data['title']} — {data['period']}"])
    ws["A1"].font = Font(bold=True, size=12)
    ws.append([" · ".join(f"{k}: {v}" for k, v in data["filters"]) or "Tanpa filter tambahan"])
    ws.append([f"{data['n']} penawaran · total S$ {data['total']:,.2f}"])
    ws.append([])
    head = ["Tanggal", "Nomor", "Berlaku s/d", "Pelanggan", "Attn", "Cabang", "Dibuat oleh", "Nilai", "Status",
            "No. penjualan", "Mata uang"]
    ws.append(head)
    hr = ws.max_row
    for c in ws[hr]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="33CCCC")
    for day in data["days"]:
        ws.append([day["label"], f"{day['n']} penawaran", None, None, None, None, None, float(day["total"])])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="EEF8F8")
        for x in day["rows"]:
            ws.append([x.date, x.number, x.valid_until, x.customer_name, x.attn, x.branch.code if x.branch else "",
                       (x.created_by.get_full_name() or x.created_by.username) if x.created_by else "",
                       float(x.subtotal), x.get_status_display(), x.sale.number if x.sale_id else "", x.currency])
            ws.cell(ws.max_row, 1).number_format = "DD-MM-YYYY"
            ws.cell(ws.max_row, 3).number_format = "DD-MM-YYYY"
    ws.append(["TOTAL (S$)", f"{data['n']} penawaran", None, None, None, None, None, float(data["total"])])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for row in ws.iter_rows(min_row=hr + 1, min_col=8, max_col=8):
        for c in row:
            c.number_format = "#,##0.00"
    for col, w in zip("ABCDEFGHIJ", (24, 26, 12, 40, 22, 8, 14, 15, 12, 16)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = ws.cell(hr + 1, 1)
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return resp
