"""Halaman piutang (v1.9.93): daftar umur piutang per pelanggan, kartu piutang (statement) PDF/Excel, pengingat."""
from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone

from core.branchscope import sales_branch_filter, sales_scope
from core.export import export_table
from core.letterhead import letterhead
from core.models import CompanySetting
from core.permissions import can, capability_required

from . import receivables as ar
from .models import Customer, Sale


@capability_required("reports.sales")
def receivable_list(request):
    """Piutang semua pelanggan: umur piutang (belum invoice / belum jatuh tempo / telat 1–30 / 31–60 / > 60)."""
    qs, bctx = sales_branch_filter(request, Sale.objects.items())
    mine = request.GET.get("mine") == "1"
    if mine:
        qs = qs.filter(salesperson=request.user)
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(customer__name__icontains=q)
    rows = ar.items(qs)
    custs = ar.by_customer(rows)
    tot = ar.summarize(rows)
    if request.GET.get("export"):
        labels = [lbl for _, lbl in ar.BUCKETS]
        data = [[c["customer"].name, c["customer"].currency, c["n"], *[c[k] for k, _ in ar.BUCKETS], c["total"],
                 c["total_sgd"]] for c in custs]
        detail = [[r["sale"].customer_name, r["invoice"].number if r["invoice"] else "", r["sale"].number,
                   r["invoice"].invoice_date if r["invoice"] else r["sale"].date, r["due"],
                   r["days"] if r["days"] and r["days"] > 0 else 0, r["sale"].currency, r["sale"].total,
                   r["sale"].amount_paid, r["balance"], dict(ar.BUCKETS)[r["bucket"]],
                   r["sale"].salesperson.display_name if r["sale"].salesperson else ""] for r in rows]
        return export_table("piutang", ["Pelanggan", "Mata uang", "Jml transaksi", *labels, "Total piutang",
                                        "Total piutang (S$)"], data,
                            request.GET.get("export"), "Piutang per pelanggan",
                            extra_sheets=[("Rincian", ["Pelanggan", "No. invoice", "No. penjualan", "Tgl invoice",
                                                       "Jatuh tempo", "Telat (hari)", "Mata uang", "Total", "Dibayar",
                                                       "Sisa", "Umur", "Sales"], detail)])
    return render(request, "sales/receivable_list.html", {"custs": custs, "tot": tot, "buckets": ar.BUCKETS,
                                                          "q": q, "mine": mine, **bctx})


@capability_required("sales.view")
def customer_statement(request, pk):
    """Kartu piutang (statement of account) satu pelanggan sebagai PDF atau Excel."""
    c = get_object_or_404(Customer, pk=pk)
    rows, tot = ar.statement(c, sales_scope(request.user, Sale.objects.items()))
    today = timezone.localdate()
    if request.GET.get("fmt") == "xlsx":
        data = [[r["invoice"].number if r["invoice"] else "", r["sale"].number, r["sale"].customer_po,
                 r["invoice"].invoice_date if r["invoice"] else r["sale"].date, r["due"],
                 r["days"] if r["days"] and r["days"] > 0 else 0, r["sale"].total, r["sale"].amount_paid,
                 r["balance"]] for r in rows]
        data.append(["TOTAL", "", "", None, None, None, sum((r["sale"].total for r in rows), ar.ZERO),
                     sum((r["sale"].amount_paid for r in rows), ar.ZERO), tot["total"]])
        return export_table(f"piutang-{c.name[:40]}", ["No. invoice", "No. penjualan", "No. PO", "Tanggal",
                                                       "Jatuh tempo", "Telat (hari)", f"Total ({c.currency})",
                                                       f"Dibayar ({c.currency})", f"Sisa ({c.currency})"],
                            data, "xlsx", f"Piutang {c.name}"[:31])
    co = CompanySetting.get()
    ctx = {"c": c, "rows": rows, "tot": tot, "buckets": ar.BUCKETS, "today": today, "co": co}
    ctx.update(letterhead(True))
    html = render_to_string("sales/statement.html", ctx, request=request)
    from weasyprint import HTML
    pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
    name = f"Statement {c.name} {today:%d-%m-%Y}".replace('"', "").replace("/", "-")[:120]
    resp = HttpResponse(pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'{"inline" if request.GET.get("inline") else "attachment"}; filename="{name}.pdf"'
    return resp


def reminder_page(request):
    """Lonceng: pengingat piutang (H-3, hari H, tiap 7 hari selama telat) + tautan stok rendah."""
    from django.core.exceptions import PermissionDenied
    if not request.user.is_authenticated:
        raise PermissionDenied
    rows = ar.reminders(request.user) if can(request.user, "reports.sales") else []
    low = 0
    if can(request.user, "stock.view"):
        from inventory.services import low_stock_levels
        low = low_stock_levels().count()
    return render(request, "sales/reminders.html", {"rows": rows, "low": low,
                                                    "n_today": sum(1 for r in rows if r["remind"])})
