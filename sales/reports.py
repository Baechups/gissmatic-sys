"""Laporan penjualan. Hanya penjualan berstatus Dikonfirmasi yang dihitung."""
from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Sum
from django.db.models.functions import TruncDate, TruncMonth
from django.shortcuts import render

from core.export import export_table
from core.money import sgd_expr
from core.permissions import capability_required
from core.utils import date_range_from_request, paginate
from inventory.models import Product

from .models import Customer, Payment, Sale, SaleLine, item_q

ZERO = Decimal("0")


def build_report(start, end, customer=None, product=None, group="daily", branch=None):
    sales = Sale.objects.items().filter(status=Sale.CONFIRMED, date__range=(start, end))   # tanpa Transaksi Project
    if branch:
        sales = sales.filter(branch=branch)
    if customer:
        sales = sales.filter(customer=customer)
    lines = SaleLine.objects.filter(sale__in=sales)
    if product:
        lines = lines.filter(product=product)
        sales = sales.filter(lines__product=product).distinct()

    r = {"start": start, "end": end, "customer": customer, "product": product, "group": group, "branch": branch}

    if product:
        agg = lines.aggregate(qty=Sum("qty"), amount=Sum(sgd_expr("line_total", "sale__")), n=Count("sale", distinct=True))
        r["product_qty"] = agg["qty"] or ZERO
        r["product_amount"] = agg["amount"] or ZERO
        r["count"] = agg["n"]
    else:
        agg = sales.aggregate(total=Sum(sgd_expr("total")), paid=Sum(sgd_expr("amount_paid")), tax=Sum(sgd_expr("tax_amount")),
                              dpp=Sum(sgd_expr("taxable_amount")), n=Count("id"))
        r["total_sales"] = agg["total"] or ZERO
        r["tax_total"] = agg["tax"] or ZERO
        r["dpp_total"] = agg["dpp"] or ZERO
        r["count"] = agg["n"]
        # Pembayaran diterima: berdasarkan TANGGAL BAYAR dalam periode (untuk penjualan aktif mana pun).
        pays = (Payment.objects.filter(item_q("sale__"), is_void=False, date__range=(start, end), sale__status=Sale.CONFIRMED)
                .exclude(method__in=Payment.NON_CASH))
        if customer:
            pays = pays.filter(sale__customer=customer)
        if branch:
            pays = pays.filter(sale__branch=branch)
        r["payments_received"] = pays.aggregate(s=Sum(sgd_expr("amount", "sale__")))["s"] or ZERO
        # Piutang: sisa tagihan saat ini dari penjualan pada periode ini.
        r["receivable_period"] = (agg["total"] or ZERO) - (agg["paid"] or ZERO)
        all_recv = Sale.objects.items().filter(status=Sale.CONFIRMED)
        if customer:
            all_recv = all_recv.filter(customer=customer)
        if branch:
            all_recv = all_recv.filter(branch=branch)
        r["receivable_all"] = all_recv.aggregate(s=Sum(sgd_expr(F("total") - F("amount_paid"))))["s"] or ZERO

    trunc = TruncMonth("date") if group == "monthly" else TruncDate("date")
    if product:
        series = (lines.annotate(p=TruncMonth("sale__date") if group == "monthly" else F("sale__date"))
                  .values("p").annotate(n=Count("sale", distinct=True), amount=Sum(sgd_expr("line_total", "sale__")), qty=Sum("qty"))
                  .order_by("p"))
    else:
        series = (sales.annotate(p=trunc).values("p")
                  .annotate(n=Count("id"), amount=Sum(sgd_expr("total")), paid=Sum(sgd_expr("amount_paid"))).order_by("p"))
    r["series"] = list(series)

    top_lines = SaleLine.objects.filter(item_q("sale__"), sale__status=Sale.CONFIRMED, sale__date__range=(start, end))
    if customer:
        top_lines = top_lines.filter(sale__customer=customer)
    if branch:
        top_lines = top_lines.filter(sale__branch=branch)
    r["top_products"] = list(
        top_lines.values("product_id", "product__sku", "product__name", "unit")
        .annotate(qty=Sum("qty"), amount=Sum(sgd_expr("line_total", "sale__")), n=Count("sale", distinct=True))
        .order_by("-qty", "product__sku")[:10]
    )
    r["sales_qs"] = sales.select_related("customer").order_by("date", "id")
    r["lines_qs"] = lines.select_related("sale", "product").order_by("sale__date", "sale__id", "position")
    return r


@capability_required("reports.sales")
def sales_report(request):
    preset, start, end = date_range_from_request(request)
    group = request.GET.get("group", "daily")
    customer = Customer.objects.filter(pk=request.GET.get("customer") or None).first()
    product = Product.objects.filter(pk=request.GET.get("product") or None).first()
    from core.branchscope import sales_locked
    from core.models import Branch
    locked = sales_locked(request.user)
    if locked:   # Sales hanya melihat cabangnya sendiri; ?branch= diabaikan
        if not request.user.branch_id:
            raise PermissionDenied("Akun Anda belum punya cabang. Minta Admin mengisi cabang di data Pengguna.")
        branch = request.user.branch
    else:
        branch = Branch.objects.filter(pk=request.GET.get("branch") or None).first() if (request.GET.get("branch") or "").isdigit() else None
    r = build_report(start, end, customer, product, group, branch)

    exp = request.GET.get("export")
    if exp:
        kind = request.GET.get("kind", "transaksi")
        fname = "laporan-penjualan-" + f"{start:%Y%m%d}-{end:%Y%m%d}" + (f"-{branch.code.lower()}" if branch else "")
        if kind == "barang" or product:
            rows = [(l.sale.date, l.sale.number, l.sale.customer_name, l.product_sku, l.product_name, l.qty, l.unit,
                     l.sale.currency, l.unit_price, l.discount_percent, l.line_total) for l in r["lines_qs"]]
            return export_table(fname + "-per-barang",
                                ["Tanggal", "No. penjualan", "Pelanggan", "SKU", "Barang", "Qty", "Satuan",
                                 "Mata uang", "Harga satuan", "Diskon %", "Total baris (sebelum pajak)"], rows, exp, "Per barang")
        if kind == "terlaris":
            rows = [(i + 1, t["product__sku"], t["product__name"], t["qty"], t["unit"], t["amount"], t["n"])
                    for i, t in enumerate(r["top_products"])]
            return export_table(fname + "-terlaris", ["Peringkat", "SKU", "Barang", "Qty", "Satuan",
                                                      "Nilai (sebelum pajak)", "Jumlah transaksi"], rows, exp, "Terlaris")
        rows = [(s.date, s.number, s.customer_name, s.currency, s.taxable_amount, s.tax_amount, s.total, s.amount_paid,
                 s.balance_due, s.total_sgd, s.get_payment_status_display()) for s in r["sales_qs"]]
        return export_table(fname, ["Tanggal", "No. penjualan", "Pelanggan", "Mata uang", "DPP", "Pajak", "Total",
                                    "Sudah dibayar", "Sisa piutang", "Total (S$)", "Status bayar"], rows, exp, "Transaksi")

    return render(request, "sales/report.html", {
        "r": r, "preset": preset, "group": group,
        "customers": Customer.objects.order_by("name"), "branch_locked": locked,
        "branches": Branch.objects.filter(pk=branch.pk) if locked else Branch.objects.all(),
        "products": Product.objects.order_by("sku"),
        "page": paginate(request, r["sales_qs"], 25) if not product else paginate(request, r["lines_qs"], 25),
    })
