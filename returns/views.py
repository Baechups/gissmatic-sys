from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.branchscope import check_sale_branch, sales_branch_filter
from core.exceptions import BusinessError
from core.letterhead import letterhead
from core.models import CompanySetting, Warehouse
from core.money import format_money, to_decimal
from core.permissions import can, capability_required
from core.utils import paginate, parse_date
from sales.models import Sale

from . import services
from .models import SaleReturn, SaleReturnLine


@capability_required("returns.manage")
def return_create(request, sale_pk):
    sale = get_object_or_404(Sale.objects.select_related("customer", "warehouse", "branch"), pk=sale_pk)
    check_sale_branch(request.user, sale)
    if sale.kind == Sale.PROJECT:
        messages.error(request, "Retur belum tersedia untuk transaksi project.")
        return redirect("ptx_detail", pk=sale.pk)
    if not sale.is_confirmed:
        messages.error(request, "Retur hanya untuk penjualan yang sudah dikonfirmasi.")
        return redirect("sale_detail", pk=sale.pk)
    rows = services.returnable(sale)
    if not any(mx > 0 for _, mx in rows):
        messages.error(request, "Tidak ada barang yang bisa diretur (belum ada surat jalan, atau sudah diretur semua).")
        return redirect("sale_detail", pk=sale.pk)
    warehouses = Warehouse.objects.order_by("code")
    post = request.POST
    if request.method == "POST":
        lines = []
        for l, mx in rows:
            q = to_decimal(post.get(f"qty-{l.pk}") or "0")
            if q and q > 0:
                lines.append({"sale_line": l, "qty": q, "condition": post.get(f"cond-{l.pk}") or SaleReturnLine.GOOD,
                              "serial_numbers": post.get(f"sn-{l.pk}", "")})
        try:
            wh = warehouses.get(pk=post.get("warehouse"))
            ret = services.create_return(request.user, sale.pk, {
                "date": parse_date(post.get("date")) or timezone.localdate(), "warehouse": wh,
                "reason": post.get("reason"), "settlement": post.get("settlement"), "book": post.get("book")}, lines)
            messages.success(request, f"Nota kredit {ret.number} dibuat ({format_money(ret.amount, currency=ret.sale.currency)}).")
            return redirect("return_detail", pk=ret.pk)
        except Warehouse.DoesNotExist:
            messages.error(request, "Pilih gudang tujuan.")
        except BusinessError as e:
            messages.error(request, e.message)
    items = [{"line": l, "max": mx, "value": services.line_value(sale, l, 1) if l.qty else 0,
              "qty": post.get(f"qty-{l.pk}", ""), "cond": post.get(f"cond-{l.pk}", "good"),
              "sn": post.get(f"sn-{l.pk}", "")} for l, mx in rows]
    return render(request, "returns/form.html", {
        "sale": sale, "items": items, "warehouses": warehouses, "settle_choices": SaleReturn.SETTLE_CHOICES,
        "today": timezone.localdate(), "post": post,
        "wh": int(post.get("warehouse") or sale.warehouse_id), "credit": services.customer_credit(sale.customer)})


@capability_required("sales.view")
def return_list(request):
    qs = SaleReturn.objects.select_related("sale", "customer", "created_by")
    qs, bctx = sales_branch_filter(request, qs, "sale__branch")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(sale__number__icontains=q) | Q(customer__name__icontains=q)
                       | Q(lines__sale_line__product_sku__icontains=q)).distinct()
    return render(request, "returns/list.html", {"page": paginate(request, qs), "q": q, **bctx})


@capability_required("sales.view")
def return_detail(request, pk):
    ret = get_object_or_404(SaleReturn.objects.select_related("sale", "customer", "warehouse", "payment",
                                                             "cash_entry", "created_by", "cancelled_by"), pk=pk)
    check_sale_branch(request.user, ret.sale)
    if request.GET.get("pdf"):
        ctx = {"ret": ret, "lines": ret.lines.select_related("sale_line"), "co": CompanySetting.get()}
        ctx.update(letterhead(True))
        html = render_to_string("returns/pdf.html", ctx, request=request)
        from weasyprint import HTML
        pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
        resp = HttpResponse(pdf, content_type="application/pdf")
        name = f"Nota kredit {ret.number} - {ret.sale.customer_name}".replace("/", "-").replace('"', "")[:120]
        resp["Content-Disposition"] = f'attachment; filename="{name}.pdf"'
        return resp
    return render(request, "returns/detail.html", {
        "ret": ret, "lines": ret.lines.select_related("sale_line__product"),
        "claims": ret.claims.all(), "can_cancel": ret.is_active and can(request.user, "returns.cancel")})


@require_POST
@capability_required("returns.cancel")
def return_cancel(request, pk):
    ret = get_object_or_404(SaleReturn.objects.select_related("sale"), pk=pk)
    check_sale_branch(request.user, ret.sale)
    try:
        services.cancel_return(request.user, pk, request.POST.get("reason"))
        messages.success(request, f"Nota kredit {ret.number} dibatalkan.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect("return_detail", pk=pk)
