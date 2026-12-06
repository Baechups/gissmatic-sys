"""Ekspor tabel ke CSV atau Excel (XLSX)."""
import csv
import datetime as dt
import io
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _text(v):
    """CSV dibuka Excel sebagai rumus bila diawali = + - @ → beri tanda petik (v1.10.88). Angka tidak disentuh."""
    return "'" + v if isinstance(v, str) and v.startswith(FORMULA_START) else v


def _cell(v):
    if isinstance(v, dt.datetime):
        return timezone.localtime(v).replace(tzinfo=None) if timezone.is_aware(v) else v
    return v


def export_table(filename_base, headers, rows, fmt="xlsx", title=None, extra_sheets=()):
    """extra_sheets: [(judul, headers, rows)] — sheet tambahan (hanya Excel; CSV memakai tabel utama saja)."""
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    if fmt == "csv":
        buf = io.StringIO()
        buf.write("﻿")  # BOM agar Excel membaca UTF-8
        w = csv.writer(buf, delimiter=";")
        w.writerow([_text(h) for h in headers])
        for r in rows:
            out = []
            for v in r:
                v = _text(_cell(v))
                if isinstance(v, Decimal):
                    v = str(v).replace(".", ",")
                elif isinstance(v, dt.datetime):
                    v = v.strftime("%d-%m-%Y %H:%M")
                elif isinstance(v, dt.date):
                    v = v.strftime("%d-%m-%Y")
                out.append("" if v is None else v)
            w.writerow(out)
        resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{filename_base}-{stamp}.csv"'
        return resp

    from openpyxl import Workbook

    wb = Workbook()
    _sheet(wb.active, title or "Data", headers, rows)
    for t, h, r in extra_sheets:
        _sheet(wb.create_sheet(), t, h, r)
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="{filename_base}-{stamp}.xlsx"'
    return resp


def _sheet(ws, title, headers, rows):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    ws.title = title[:31]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
    widths = [len(str(h)) for h in headers]
    for r in rows:
        vals = []
        for v in r:
            v = _cell(v)
            if isinstance(v, Decimal):
                v = float(v) if v != v.to_integral() else int(v)
            vals.append(v)
        ws.append(vals)
        for i, v in enumerate(vals):
            widths[i] = min(max(widths[i], len(str(v)) if v is not None else 0), 50)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w + 2
    for row in ws.iter_rows(min_row=2):
        for c in row:
            if isinstance(c.value, dt.datetime):
                c.number_format = "DD-MM-YYYY HH:MM"
            elif isinstance(c.value, dt.date):
                c.number_format = "DD-MM-YYYY"
            elif c.data_type == "f":
                c.data_type = "s"      # teks dari data ("=..."), bukan rumus (v1.10.88)
            elif isinstance(c.value, (int, float)):
                c.number_format = "#,##0.##"
    ws.freeze_panes = "A2"
