"""Menu Barang Keluar (v1.10.52): daftar stok keluar + form Barang Keluar manual (inventory.issues)."""
from django.contrib import messages
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.exceptions import BusinessError
from core.export import export_table
from core.idempotency import new_token, parse_token
from core.models import Warehouse
from core.money import to_decimal
from core.permissions import capability_required
from core.utils import paginate, parse_date

from . import issues
from .models import Product, StockIssue, StockMovement


@capability_required("stock.view")
def issue_list(request):
    qs = issues.outgoing()
    q = request.GET.get("q", "").strip()
    wh, kind = request.GET.get("warehouse", ""), request.GET.get("jenis", "")
    dfrom, dto = parse_date(request.GET.get("date_from")), parse_date(request.GET.get("date_to"))
    if q:
        qs = qs.filter(Q(product__sku__icontains=q) | Q(product__name__icontains=q) | Q(reference__icontains=q))
    if wh.isdigit():
        qs = qs.filter(warehouse_id=wh)
    if kind in issues.KINDS:
        qs = qs.filter(movement_type__in=issues.KINDS[kind][1])
    if dfrom:
        qs = qs.filter(created_at__date__gte=dfrom)
    if dto:
        qs = qs.filter(created_at__date__lte=dto)
    if request.GET.get("export"):
        rows = [(m.created_at, m.get_movement_type_display(), m.reference, m.product.sku, m.product.name,
                 m.warehouse.name, -m.qty_change, m.product.unit, m.reason,
                 m.created_by.username if m.created_by else "") for m in qs[:20000]]
        return export_table("barang-keluar", ["Waktu", "Jenis", "Referensi", "SKU", "Nama", "Gudang", "Qty keluar",
                                              "Satuan", "Tujuan / alasan", "Dicatat oleh"], rows,
                            request.GET.get("export"), "Barang keluar")
    total = -(qs.aggregate(t=Sum("qty_change"))["t"] or 0)
    page = paginate(request, qs, 30)
    docs = dict(StockIssue.objects.filter(number__in={m.reference for m in page}).values_list("number", "pk"))
    for m in page:
        m.out_qty = -m.qty_change
        m.is_back = m.qty_change > 0
        m.badge = issues.BADGE.get(m.movement_type, "b-grey")
        m.issue_pk = docs.get(m.reference)
    return render(request, "inventory/issue_list.html", {
        "page": page, "total": total, "count": page.paginator.count, "q": q, "warehouse": wh, "jenis": kind,
        "date_from": request.GET.get("date_from", ""), "date_to": request.GET.get("date_to", ""),
        "warehouses": Warehouse.objects.all(), "kinds": [(k, v[0]) for k, v in issues.KINDS.items()]})


def _posted_lines(post):
    out, missing = [], []
    for sku, qty in zip(post.getlist("sku"), post.getlist("qty")):
        sku = sku.strip()
        if not sku and not qty.strip():
            continue
        p = Product.objects.filter(sku__iexact=sku, is_active=True).first() if sku else None
        if p is None:
            missing.append(sku or "(kosong)")
        out.append({"product": p, "sku": sku, "qty": to_decimal(qty or "0")})
    return out, missing


@capability_required("stock.manage")
def issue_form(request):
    warehouses = Warehouse.objects.filter(is_active=True)
    rows, error = [{"sku": "", "qty": ""}], ""
    head = {"date": timezone.localdate().isoformat(), "warehouse": "", "reason": "", "notes": "", "token": new_token()}
    if request.method == "POST":
        head = {k: request.POST.get(k, "") for k in ("date", "warehouse", "reason", "notes", "token")}
        rows, missing = _posted_lines(request.POST)
        wh = warehouses.filter(pk=head["warehouse"] if head["warehouse"].isdigit() else 0).first()
        date = parse_date(head["date"])
        token = parse_token(head["token"])
        try:
            if missing:
                raise BusinessError("Barang tidak ditemukan: " + ", ".join(missing))
            if wh is None or date is None:
                raise BusinessError("Isi tanggal dan gudang.")
            issue = issues.create_issue(request.user, {"date": date, "warehouse": wh, "reason": head["reason"],
                                                       "notes": head["notes"]},
                                        rows, source_key=f"form|{token}" if token else None)
            messages.success(request, f"Barang keluar {issue.number} dicatat. Stok {wh.name} berkurang.")
            return redirect(reverse("issue_detail", args=[issue.pk]))
        except BusinessError as e:
            error = e.message
        rows = [{"sku": r["sku"], "qty": r["qty"]} for r in rows] or [{"sku": "", "qty": ""}]
    return render(request, "inventory/issue_form.html", {
        "head": head, "rows": rows, "error": error, "warehouses": warehouses, "reasons": StockIssue.REASON_CHOICES})


def _get(request, pk):
    return get_object_or_404(StockIssue.objects.select_related("warehouse", "created_by", "voided_by"), pk=pk)


@capability_required("stock.view")
def issue_detail(request, pk):
    issue = _get(request, pk)
    return render(request, "inventory/issue_detail.html", {
        "issue": issue, "lines": issue.lines.select_related("product"),
        "movements": StockMovement.objects.filter(reference=issue.number, warehouse=issue.warehouse,
                                                  movement_type__in=[StockMovement.OUT, StockMovement.OUT_VOID])
        .select_related("product", "created_by")})


@require_POST
@capability_required("stock.manage")
def issue_void(request, pk):
    issue = _get(request, pk)
    try:
        issues.void_issue(issue.pk, request.user, request.POST.get("reason", ""))
        messages.success(request, f"Barang keluar {issue.number} dibatalkan. Stok kembali.")
    except BusinessError as e:
        messages.error(request, e.message)
    return redirect(reverse("issue_detail", args=[issue.pk]))


@capability_required("stock.manage")
def issue_lookup(request):
    """Saran barang + stok bebas di gudang terpilih (maks. 15) untuk form Barang Keluar."""
    q = request.GET.get("q", "").strip()
    wh = Warehouse.objects.filter(pk=request.GET.get("wh") or 0).first()
    qs = Product.objects.filter(is_active=True)
    for t in q.split()[:4]:
        qs = qs.filter(Q(sku__icontains=t) | Q(name__icontains=t))
    items = list(qs.order_by("sku")[:15]) if q else []
    return JsonResponse({"results": [{"sku": p.sku, "name": p.name[:120], "unit": p.unit,
                                      "free": float(issues.free_stock(p, wh)) if wh else None} for p in items]})
