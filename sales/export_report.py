"""Export hasil penjualan per hari / bulan / tahun ke Excel atau PDF.

- Semua user: semua sales atau satu sales tertentu — tetap hanya cabangnya sendiri (Owner/Admin/Super finance:
  semua cabang). Sejak v1.9.85 Sales tidak lagi dibatasi ke penjualannya sendiri.
- Pilihan Cabang (v1.10.69): Owner/Admin/Super finance boleh memilih satu cabang / "Belum ada cabang"; user lain
  tetap terkunci ke cabangnya (parameter branch diabaikan, dibatasi sales_scope).
- Hanya penjualan berstatus Dikonfirmasi (draft & batal tidak dihitung).
"""
import calendar
import datetime as dt
import io
from collections import OrderedDict
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from core.exceptions import BusinessError
from core.utils import MONTHS
from core.permissions import ADMIN, FINANCE, OWNER, user_roles

from .models import Sale, SaleLine

ZERO = Decimal("0")


def _sgd(sale, value):
    from core.money import to_sgd
    return to_sgd(value, sale.currency, sale.eur_rate)


def is_manager(user):
    """Owner/Admin/Finance: boleh export semua sales (tetap dibatasi cabang lewat sales_scope)."""
    return bool({OWNER, ADMIN, FINANCE} & user_roles(user)) or user.is_superuser


def _sales_name(u):
    return (getattr(u, "display_name", "") or u.get_full_name() or u.username) if u else "–"


def resolve(request):
    """Baca parameter → dict filter. Melempar BusinessError bila tidak valid / tidak berhak."""
    g = request.GET
    period = g.get("period", "month")
    today = timezone.localdate()
    try:
        if period == "day":
            d = dt.date.fromisoformat(g.get("date") or today.isoformat())
            start = end = d
            label, slug = f"{d.day} {MONTHS[d.month]} {d.year}", d.isoformat()
        elif period == "year":
            y = int(g.get("year") or today.year)
            start, end = dt.date(y, 1, 1), dt.date(y, 12, 31)
            label, slug = f"Year {y}", str(y)
        else:
            period = "month"
            y, m = (int(x) for x in (g.get("month") or f"{today:%Y-%m}").split("-")[:2])
            start, end = dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])
            label, slug = f"{MONTHS[m]} {y}", f"{y}-{m:02d}"
    except (ValueError, IndexError):
        raise BusinessError("Periode export tidak valid.")

    from accounts.models import User
    who = g.get("sales", "me")
    mgr = True       # v1.9.85: semua user boleh memilih semua sales / sales lain (dibatasi cabang lewat sales_scope)
    if who == "all" and mgr:
        person, who_label, who_slug = None, "Semua sales", "semua-sales"
    elif who.isdigit() and mgr:
        person = User.objects.filter(pk=int(who)).first()
        if not person:
            raise BusinessError("Sales tidak ditemukan.")
        who_label, who_slug = _sales_name(person), slugify(person.username) or "sales"
    else:  # Sales biasa selalu dibatasi ke dirinya sendiri
        person = request.user
        who_label, who_slug = _sales_name(person), slugify(person.username) or "saya"
    from core.branchscope import sales_locked
    from core.models import Branch
    b = g.get("branch", "")
    branch, branch_label, branch_slug = "", "", ""     # "" = semua cabang yang boleh dilihat
    if not sales_locked(request.user):
        if b == "none":
            branch, branch_label, branch_slug = "none", "Belum ada cabang", "tanpa-cabang-"
        elif b.isdigit():
            obj = Branch.objects.filter(pk=int(b)).first()
            if not obj:
                raise BusinessError("Cabang tidak ditemukan.")
            branch, branch_label, branch_slug = obj.pk, obj.name, f"{slugify(obj.code) or 'cabang'}-"
    fmt = "pdf" if g.get("fmt") == "pdf" else "xlsx"
    return {"period": period, "start": start, "end": end, "label": label, "person": person, "viewer": request.user,
            "who_label": who_label, "branch": branch, "branch_label": branch_label, "fmt": fmt,
            "filename": f"penjualan-{slug}-{branch_slug}{who_slug}"}


def collect(f):
    qs = (Sale.objects.items().filter(status=Sale.CONFIRMED, date__gte=f["start"], date__lte=f["end"])
          .select_related("branch", "salesperson", "created_by").prefetch_related("invoices").order_by("date", "number"))
    if f.get("viewer") is not None:
        from core.branchscope import sales_scope
        qs = sales_scope(f["viewer"], qs)
    if f.get("branch") == "none":
        qs = qs.filter(branch__isnull=True)
    elif f.get("branch"):
        qs = qs.filter(branch_id=f["branch"])
    if f["person"] is not None:
        p = f["person"]
        qs = qs.filter(Q(salesperson=p) | Q(salesperson__isnull=True, created_by=p))
    sales = list(qs)
    lines = list(SaleLine.objects.filter(sale__in=sales).select_related("sale", "sale__salesperson", "sale__quotation")
                 .order_by("sale__date", "sale__number", "position", "id"))

    def bucket():
        return {"n": 0, "total": ZERO, "paid": ZERO, "due": ZERO}

    def add(b, s):
        # ringkasan gabungan dalam S$ (penjualan EUR × kurs dokumennya)
        b["n"] += 1; b["total"] += _sgd(s, s.total); b["paid"] += _sgd(s, s.amount_paid); b["due"] += _sgd(s, s.balance_due)

    by_time = OrderedDict()
    if f["period"] == "month":
        for day in range(1, f["end"].day + 1):
            by_time[f"{day:02d}-{f['start'].month:02d}-{f['start'].year}"] = bucket()
    elif f["period"] == "year":
        for m in range(1, 13):
            by_time[MONTHS[m]] = bucket()
    by_sales, by_branch, grand = OrderedDict(), OrderedDict(), bucket()
    for s in sales:
        if f["period"] == "month":
            add(by_time[f"{s.date:%d-%m-%Y}"], s)
        elif f["period"] == "year":
            add(by_time[MONTHS[s.date.month]], s)
        add(by_sales.setdefault(_sales_name(s.salesperson or s.created_by), bucket()), s)
        add(by_branch.setdefault(s.branch.name if s.branch else "Tanpa cabang", bucket()), s)
        add(grand, s)
    for s in sales:
        invs = sorted(s.invoices.all(), key=lambda i: (i.invoice_date, i.pk))     # bisa > 1 (per surat jalan, v1.10.61)
        s.x_invoice = ", ".join(i.number for i in invs)
        s.x_sales = _sales_name(s.salesperson or s.created_by)
        s.x_branch = s.branch.code if s.branch else ""
        s.x_late = s.days_late or ""
    return {"sales": sales, "lines": lines, "by_time": by_time, "by_sales": by_sales,
            "by_branch": by_branch, "grand": grand, "show_people": f["person"] is None}


# ------------------------------------------------------------------ Label pricing (mis. P12-3.5x1.45)

def _n(v):
    return format(Decimal(v).normalize(), "f")


def pricing_label(line, sale, qline=None):
    """Ringkasan cara harga dihitung, seperti catatan marketing: P12-3.5x1.45, PNET-30%, Up3% P9x1.46, +2/PC."""
    if not line.list_price:
        label = "MANUAL"
    else:
        lvl = line.price_level or sale.price_level or 1
        minus = line.price_minus if line.price_minus is not None else (sale.price_minus or 0)
        up = line.price_up if line.price_up is not None else (sale.price_up or 0)
        if (line.list_currency or "SGD") == "SGD":
            label = "PNET" + (f"+{_n(up)}%" if up else "") + (f" P{lvl}" if lvl and lvl != 1 else "") + \
                (f"-{_n(minus)}%" if minus else "")
        else:
            label = (f"Up{_n(up)}% " if up else "") + f"P{lvl}" + (f"-{_n(minus)}" if minus else "")
            if sale.eur_rate:
                label += f"x{_n(sale.eur_rate)}"
    ship = getattr(qline, "ship_per_unit", 0) or 0
    if ship:
        label += f"+{_n(ship)}/PC"
    return label


def _qlines(sale):
    """{SKU: baris penawaran} dari QTT asal penjualan (untuk ongkir/pc & catatan stok)."""
    from django.core.exceptions import ObjectDoesNotExist
    try:
        q = sale.quotation
    except ObjectDoesNotExist:
        return {}
    return {(l.product.sku if l.product else l.type_code).upper(): l for l in q.lines.select_related("product")}


# ------------------------------------------------------------------ Excel

def to_xlsx(f, data):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="33CCCC")
    bold = Font(bold=True)
    money = "#,##0.00"

    def sheet(ws, title_rows, headers, rows, money_cols=(), total=None, widths=None):
        r = 1
        for t in title_rows:
            ws.cell(row=r, column=1, value=t).font = Font(bold=True, size=13 if r == 1 else 11)
            r += 1
        r += 1
        for c, h in enumerate(headers, 1):
            cell = ws.cell(row=r, column=c, value=h)
            cell.font = bold; cell.fill = head_fill; cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.freeze_panes = ws.cell(row=r + 1, column=1)
        for row in rows:
            r += 1
            for c, v in enumerate(row, 1):
                cell = ws.cell(row=r, column=c, value=v)
                if c in money_cols:
                    cell.number_format = money
                elif isinstance(v, dt.date):
                    cell.number_format = "DD-MM-YYYY"
        if total:
            r += 1
            for c, v in enumerate(total, 1):
                cell = ws.cell(row=r, column=c, value=v)
                cell.font = bold
                if c in money_cols:
                    cell.number_format = money
        for i, w in enumerate(widths or [], 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    titles = [f"Laporan Penjualan — {f['label']}" + (f" · Cabang {f['branch_label']}" if f["branch_label"] else ""),
              f"Sales: {f['who_label']}",
              f"Hanya penjualan terkonfirmasi · dicetak {timezone.localtime():%d-%m-%Y %H:%M}"]
    g = data["grand"]

    # 1) Ringkasan
    ws = wb.active; ws.title = "Ringkasan"
    rows = []
    if data["by_time"]:
        rows += [[k, b["n"], b["total"], b["paid"], b["due"]] for k, b in data["by_time"].items()]
    sheet(ws, titles, ["Tanggal" if f["period"] == "month" else ("Bulan" if f["period"] == "year" else "Periode"),
                       "Jumlah transaksi", "Total", "Dibayar", "Sisa"],
          rows or [[f["label"], g["n"], g["total"], g["paid"], g["due"]]], money_cols=(3, 4, 5),
          total=["TOTAL", g["n"], g["total"], g["paid"], g["due"]], widths=[18, 16, 18, 18, 18])
    if data["show_people"]:
        r = ws.max_row + 2
        for name, groups in (("Per sales", data["by_sales"]), ("Per cabang", data["by_branch"])):
            ws.cell(row=r, column=1, value=name).font = bold
            r += 1
            for c, h in enumerate(["Nama", "Jumlah transaksi", "Total", "Dibayar", "Sisa"], 1):
                cell = ws.cell(row=r, column=c, value=h); cell.font = bold; cell.fill = head_fill
            for k, b in groups.items():
                r += 1
                for c, v in enumerate([k, b["n"], b["total"], b["paid"], b["due"]], 1):
                    cell = ws.cell(row=r, column=c, value=v)
                    if c >= 3:
                        cell.number_format = money
            r += 2

    # 2) Transaksi
    ws = wb.create_sheet("Transaksi")
    rows = [[s.date, s.number, s.x_invoice, s.customer_name, s.customer_po, s.customer_po_date, s.x_branch, s.x_sales,
             s.get_payment_status_display(), s.subtotal, s.tax_amount, s.total, s.amount_paid, s.balance_due, s.x_late,
             s.currency] for s in data["sales"]]
    sheet(ws, titles, ["Tanggal", "No. penjualan", "Invoice", "Pelanggan", "No. PO", "Tgl PO", "Cabang", "Sales",
                       "Status bayar", "Subtotal", "GST", "Total", "Dibayar", "Sisa", "Telat (hari)", "Mata uang"],
          rows, money_cols=(10, 11, 12, 13, 14),
          total=["TOTAL (S$)", f"{g['n']} transaksi", "", "", "", "", "", "", "",
                 sum((_sgd(s, s.subtotal) for s in data["sales"]), ZERO),
                 sum((_sgd(s, s.tax_amount) for s in data["sales"]), ZERO),
                 g["total"], g["paid"], g["due"], "", "S$"],
          widths=[12, 18, 18, 32, 16, 12, 8, 16, 16, 15, 13, 15, 15, 15, 11, 10])

    # 3) Rincian barang
    ws = wb.create_sheet("Rincian barang")
    qmap = {}
    rows = []
    for l in data["lines"]:
        if l.sale_id not in qmap:
            qmap[l.sale_id] = _qlines(l.sale)
        ql = qmap[l.sale_id].get(l.product_sku.upper())
        rows.append([l.sale.date, l.sale.number, l.sale.customer_name, l.sale.customer_po, l.sale.customer_po_date,
                     _sales_name(l.sale.salesperson), l.product_sku, l.product_name, l.qty, l.unit, l.unit_price,
                     l.line_total, (ql.stock_note if ql else ""), pricing_label(l, l.sale, ql), l.sale.currency])
    sheet(ws, titles, ["Tanggal", "No. penjualan", "Pelanggan", "No. PO", "Tgl PO", "Sales", "Type", "Deskripsi", "Qty",
                       "Satuan", "Harga", "Total", "Stock", "Pricing", "Mata uang"], rows, money_cols=(11, 12),
          total=["TOTAL (S$)", "", "", "", "", "", "", "", sum((l.qty for l in data["lines"]), ZERO), "", "",
                 sum((_sgd(l.sale, l.line_total) for l in data["lines"]), ZERO), "", "", "S$"],
          widths=[12, 18, 30, 18, 12, 16, 22, 50, 8, 8, 15, 16, 22, 24, 10])
    for r in range(1, ws.max_row + 1):          # kolom Pricing merah seperti catatan marketing
        c = ws.cell(row=r, column=14)
        if r > 5 and c.value:
            c.font = Font(color="C00000", bold=True)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ PDF

def to_pdf(f, data, user):
    from django.conf import settings
    from django.template.loader import render_to_string
    from weasyprint import HTML

    from core.letterhead import letterhead
    html = render_to_string("sales/export_pdf.html", {
        "f": f, "d": data, "printed_at": timezone.localtime(), "printed_by": _sales_name(user),
        **letterhead(for_pdf=True)})
    return HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
