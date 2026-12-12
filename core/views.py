from decimal import Decimal

from core.money import sgd_expr

from django.contrib import messages
from django.db.models import Count, F, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import audit
from .forms import CompanySettingForm
from .models import AuditLog, CompanySetting
from .permissions import can, capability_required
from .utils import paginate


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


def robots_txt(request):
    """v1.10.26: ERP internal — larang semua mesin pencari mengindeks."""
    return HttpResponse("User-agent: *\nDisallow: /\n", content_type="text/plain")


def favicon(request):
    """Browser lama yang tetap meminta /favicon.ico → ikon SVG di static (bukan 404/redirect ke login)."""
    from django.templatetags.static import static
    return redirect(static("img/favicon.svg"), permanent=True)


def dashboard(request):
    from sales.models import Sale

    user = request.user
    today = timezone.localdate()
    ctx = {"today": today}

    if can(user, "reports.sales"):
        from .branchscope import sales_scope
        mine = sales_scope(user, Sale.objects.items())   # Sales: hanya cabangnya; tanpa Transaksi Project
        confirmed = mine.filter(status=Sale.CONFIRMED)
        agg_today = confirmed.filter(date=today).aggregate(t=Sum(sgd_expr("total")), n=Count("id"))
        agg_month = confirmed.filter(date__year=today.year, date__month=today.month).aggregate(t=Sum(sgd_expr("total")), n=Count("id"))
        recv = confirmed.filter(~Q(payment_status=Sale.PAID)).aggregate(
            t=Sum(sgd_expr(F("total") - F("amount_paid"))), n=Count("id"))
        import datetime as dt

        from sales.receivables import due_by_due_date
        t, n = due_by_due_date(confirmed, today, hi=today - dt.timedelta(days=1))
        overdue = {"t": t, "n": n}
        ctx.update({
            "sales_today": agg_today["t"] or Decimal("0"), "sales_today_n": agg_today["n"],
            "sales_month": agg_month["t"] or Decimal("0"), "sales_month_n": agg_month["n"],
            "receivable": recv["t"] or Decimal("0"), "receivable_n": recv["n"],
            "overdue": overdue["t"] or Decimal("0"), "overdue_n": overdue["n"],
            "drafts_n": mine.filter(status=Sale.DRAFT).count(),
            "recent_sales": mine.select_related("customer").exclude(status=Sale.DRAFT)[:6],
        })
        from .dashboard import build
        ctx.update(build(user, today))

    if can(user, "sales.manage"):
        from quotations.followup import due
        ctx["followups"] = due(user)

    if can(user, "stock.view"):
        from .dashboard import low_stock
        low = low_stock(user)             # v1.10.108: per cabang seperti angka penjualan
        ctx["low_stock"] = low[:8]
        ctx["low_stock_n"] = low.count()

    from . import dashlayout
    ctx.update(can_sales=can(user, "reports.sales"), can_stock=can(user, "stock.view"))
    ctx["dash_cards"], ctx["dash_choices"] = dashlayout.arrange(user.dashboard_layout, ctx)
    return render(request, "core/dashboard.html", ctx)


@require_POST
def dashboard_layout(request):
    """Simpan widget dashboard user ini (panel Atur widget, menu ⋯, tahan-geser). {"reset": true} = kembali ke bawaan."""
    import json

    from . import dashlayout
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"ok": False}, status=400)
    user = request.user
    user.dashboard_layout = {} if data.get("reset") else dashlayout.clean(data)
    user.save(update_fields=["dashboard_layout"])
    return JsonResponse({"ok": True})


def guide(request):
    """Panduan ERP (v1.10.16) — semua user yang login; bagian untuk perannya ditandai."""
    from .guide import TEMPLATE, for_user
    toc, version, roles, yours = for_user(request.user)
    return render(request, "core/guide.html", {"toc": toc, "version": version, "roles": roles, "yours": yours,
                                               "guide_template": TEMPLATE})


@capability_required("settings.company")
def company_settings(request):
    obj = CompanySetting.get()
    before = {f: str(getattr(obj, f)) for f in ["name", "address", "phone", "email", "tax_name", "tax_rate",
                                                  "tax_default_on", "payment_terms_days", "bank_info"]}
    form = CompanySettingForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        had_stamp = bool(obj.stamp_data)
        obj = form.save()
        after = {f: str(getattr(obj, f)) for f in before}
        audit.log(request.user, "pengaturan.perusahaan", obj, data={"sebelum": before, "sesudah": after})
        if bool(obj.stamp_data) != had_stamp or form.cleaned_data.get("stamp"):
            audit.log(request.user, "pengaturan.stempel", obj,
                      data={"aksi": "unggah" if obj.stamp_data else "hapus"})
        messages.success(request, "Pengaturan perusahaan disimpan.")
        return redirect("company_settings")
    return render(request, "core/company_settings.html", {"form": form, "obj": obj})


@capability_required("audit.view")
def audit_list(request):
    qs = AuditLog.objects.all()
    q = request.GET.get("q", "").strip()
    action = request.GET.get("action", "").strip()
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(object_repr__icontains=q) | Q(reason__icontains=q))
    if action:
        qs = qs.filter(action__startswith=action)
    actions = ["stok", "penjualan", "pembayaran", "invoice", "pengguna", "pengaturan", "barang", "pelanggan"]
    return render(request, "core/audit_list.html", {"page": paginate(request, qs, 50), "q": q, "action": action, "actions": actions})


def notif_panel(request):
    """Isi panel lonceng (dimuat saat lonceng diklik)."""
    from . import notify
    items = notify.panel_items(request.user)
    return render(request, "partials/notif_panel.html", {
        "items": items, "general": notify.general_items(request.user),
        "unread": sum(1 for n in items if not n.read_at), "badge": notify.badge(request.user)})


def notif_count(request):
    from . import health, notify
    health.check()                       # v1.10.106: peringatan dini memori server (paling sering 1×/menit)
    return JsonResponse({"badge": notify.badge(request.user)})


@require_POST
def notif_read_all(request):
    from . import notify
    notify.mark_all_read(request.user)
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"badge": notify.badge(request.user)})
    return redirect("reminders")


def notif_open(request, pk):
    """Buka notifikasi: tandai dibaca lalu ke halamannya."""
    from django.utils import timezone

    from .models import Notification
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    if not n.read_at:
        n.read_at = timezone.now()
        n.save(update_fields=["read_at"])
    return redirect(n.url)


def permission_denied(request, exception=None):
    msg = str(exception) if exception and str(exception) else "Anda tidak memiliki izin untuk membuka halaman ini."
    return render(request, "403.html", {"message": msg}, status=403)


def not_found(request, exception=None):
    return render(request, "404.html", status=404)
