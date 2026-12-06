from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone

from core.branchscope import sales_branch_filter, sales_locked
from core.exceptions import BusinessError
from core.letterhead import letterhead
from core.models import CompanySetting
from core.money import to_decimal
from core.permissions import capability_required
from core.utils import paginate, parse_date
from inventory.models import Product
from sales.models import Customer

from . import services
from .models import Claim


def _check(user, c):
    from django.core.exceptions import PermissionDenied
    if sales_locked(user) and c.branch_id and c.branch_id != user.branch_id:
        raise PermissionDenied("Data ini milik cabang lain.")


@capability_required("delivery.manage")
def claim_list(request):
    qs = Claim.objects.select_related("customer", "product", "branch")
    qs, bctx = sales_branch_filter(request, qs)
    status = request.GET.get("status", "open")
    q = request.GET.get("q", "").strip()
    if status == "open":
        qs = qs.exclude(status=Claim.DONE)
    elif status in dict(Claim.STATUS_CHOICES):
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(serial__icontains=q) | Q(new_serial__icontains=q)
                       | Q(customer__name__icontains=q) | Q(product__sku__icontains=q) | Q(principal_ref__icontains=q))
    return render(request, "rma/list.html", {"page": paginate(request, qs), "status": status, "q": q,
                                             "statuses": Claim.STATUS_CHOICES, **bctx})


@capability_required("delivery.manage")
def claim_create(request):
    p = request.POST if request.method == "POST" else request.GET
    sn_info, until = (services.lookup_serial(p["sn"]) if p.get("sn") else (None, None))
    if request.method == "POST":
        try:
            cust = Customer.objects.get(pk=p.get("customer"))
            from inventory.catalog import pick
            sku = (p.get("product") or "").strip()
            # SN dikenal → barang persis dari surat jalannya
            prod = sn_info.product if sn_info and sn_info.product.sku.lower() == sku.lower() else pick(sku)
            if prod is None:
                raise Product.DoesNotExist
            c = services.create_claim(request.user, {
                "date": parse_date(p.get("date")) or timezone.localdate(), "customer": cust, "product": prod,
                "serial": p.get("sn", ""), "qty": to_decimal(p.get("qty") or "1"), "complaint": p.get("complaint"),
                "principal": p.get("principal")})
            messages.success(request, f"Klaim {c.number} dibuat.")
            return redirect("claim_detail", pk=c.pk)
        except Customer.DoesNotExist:
            messages.error(request, "Pilih pelanggan.")
        except Product.DoesNotExist:
            messages.error(request, "SKU barang tidak ditemukan.")
        except BusinessError as e:
            messages.error(request, e.message)
    init = {"customer": p.get("customer") or (sn_info.customer_id if sn_info else ""),
            "product": p.get("product") or (sn_info.product.sku if sn_info else ""),
            "sn": p.get("sn", ""), "qty": p.get("qty", "1"), "complaint": p.get("complaint", ""),
            "principal": p.get("principal", ""), "date": p.get("date") or timezone.localdate().isoformat()}
    return render(request, "rma/form.html", {"init": init, "sn_info": sn_info, "until": until,
                                             "customers": Customer.objects.filter(is_active=True).only("id", "name")})


@capability_required("delivery.manage")
def claim_detail(request, pk):
    c = get_object_or_404(Claim.objects.select_related("customer", "product", "sale", "sale_return", "branch"), pk=pk)
    _check(request.user, c)
    if request.method == "POST":
        p = request.POST
        try:
            services.update_claim(request.user, c.pk, {
                "status": p.get("status"), "principal": p.get("principal"), "principal_ref": p.get("principal_ref"),
                "sent_on": parse_date(p.get("sent_on")), "result": p.get("result"), "new_serial": p.get("new_serial"),
                "closed_on": parse_date(p.get("closed_on")), "notes": p.get("notes"), "note": p.get("note")})
            messages.success(request, "Klaim diperbarui.")
            return redirect("claim_detail", pk=pk)
        except BusinessError as e:
            messages.error(request, e.message)
    if request.GET.get("pdf"):
        ctx = {"c": c, "co": CompanySetting.get(), "today": timezone.localdate()}
        ctx.update(letterhead(True))
        html = render_to_string("rma/pdf.html", ctx, request=request)
        from weasyprint import HTML
        pdf = HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf()
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'attachment; filename="Tanda terima {c.number}.pdf"'
        return resp
    return render(request, "rma/detail.html", {"c": c, "logs": c.logs.select_related("created_by"),
                                               "statuses": Claim.STATUS_CHOICES, "results": Claim.RESULT_CHOICES,
                                               "flow": services.FLOW})
