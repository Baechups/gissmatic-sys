"""Laporan laba kotor & komisi sales — khusus Owner (v1.9.96)."""
import datetime as dt

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from core import audit
from core.branchscope import branch_filter
from core.export import export_table
from core.money import to_decimal
from core.permissions import capability_required, user_roles
from core.utils import month_bounds

from . import profit
from .models import Sale


def _month(request):
    today = timezone.localdate()
    try:
        y, m = (int(x) for x in request.GET.get("month", "").split("-"))
        dt.date(y, m, 1)
    except (ValueError, TypeError):
        y, m = today.year, today.month
    return y, m


@capability_required("reports.profit")
def profit_report(request):
    y, m = _month(request)
    start, end = month_bounds(y, m)
    group = request.GET.get("group", "salesperson")
    if group not in dict(profit.GROUPS):
        group = "salesperson"
    qs, bctx = branch_filter(request, Sale.objects.items().filter(date__range=(start, end)))
    lines = profit.line_rows(profit.confirmed_sales(qs))
    rows = profit.summarize(lines, group)
    tot = profit.total(lines)
    missing = sorted({(r["line"].product_sku, r["line"].product_id) for r in lines if r["cost"] is None})
    if request.GET.get("export"):
        label = dict(profit.GROUPS)[group]
        data = [[d["label"], d["revenue"], d["missing"], d["cost"], d["profit"],
                 round(d["margin"], 1) if d["margin"] is not None else None] for d in rows]
        detail = [[r["sale"].date, r["sale"].number, r["sale"].customer_name,
                   r["sale"].salesperson.display_name if r["sale"].salesperson else "", r["line"].product_sku,
                   r["qty"], r["revenue"], r["cost"], (r["revenue"] - r["cost"]) if r["cost"] is not None else None]
                  for r in lines]
        return export_table(f"laba-kotor-{y:04d}-{m:02d}", [label, "Penjualan (DPP)", "Tanpa HPP", "HPP",
                                                            "Laba kotor", "Margin %"], data,
                            "xlsx", f"Laba kotor per {label.lower()}"[:31],
                            extra_sheets=[("Rincian barang", ["Tanggal", "No. penjualan", "Pelanggan", "Sales", "SKU",
                                                              "Qty", "Penjualan (DPP)", "HPP", "Laba"], detail)])
    return render(request, "sales/profit.html", {"rows": rows, "tot": tot, "group": group, "groups": profit.GROUPS,
                                                 "month": f"{y:04d}-{m:02d}", "period": start, "missing": missing,
                                                 **bctx})


@capability_required("reports.profit")
def commission_report(request):
    from accounts.models import User
    y, m = _month(request)
    start, end = month_bounds(y, m)
    # yang bisa diberi tarif: user peran Sales + siapa pun yang tercatat sebagai sales di penjualan terkonfirmasi
    handled = set(Sale.objects.items().filter(status=Sale.CONFIRMED, salesperson__isnull=False)
                  .values_list("salesperson_id", flat=True))
    sellers = [u for u in User.objects.filter(is_active=True).select_related("branch").order_by("full_name", "username")
               if "sales" in user_roles(u) or u.pk in handled]
    if request.method == "POST":
        changed = []
        for u in sellers:
            raw = request.POST.get(f"rate-{u.pk}", "").strip()
            rate = to_decimal(raw, None) if raw else None
            basis = request.POST.get(f"basis-{u.pk}") or "profit"
            if rate is not None and not (0 <= rate <= 100):
                messages.error(request, f"Tarif {u.display_name} harus 0–100%.")
                return redirect(request.get_full_path())
            if (u.commission_rate, u.commission_basis) != (rate, basis):
                u.commission_rate, u.commission_basis = rate, basis
                u.save(update_fields=["commission_rate", "commission_basis"])
                changed.append(f"{u.username}={rate}% {basis}")
        if changed:
            audit.log(request.user, "komisi.tarif", None, data={"ubah": changed})
        messages.success(request, "Tarif komisi disimpan.")
        return redirect(f"{request.path}?month={y:04d}-{m:02d}")
    excl = request.GET.get("late", "90")
    late_days = int(excl) if excl.isdigit() else 0
    rows = profit.commission(start, end, late_days)
    if request.GET.get("export"):
        data = [[d["user"].display_name, d["n"], d["paid"], d["revenue"], d["profit"], d["rate"],
                 "Laba kotor" if d["basis"] != "revenue" else "Omzet", d["amount"], d["excluded"]] for d in rows]
        return export_table(f"komisi-{y:04d}-{m:02d}", ["Sales", "Jml pembayaran", "Pembayaran masuk", "DPP terbayar",
                                                        "Laba kotor terbayar", "Tarif %", "Dasar", "Komisi",
                                                        "Dikecualikan (telat)"], data, "xlsx", "Komisi")
    return render(request, "sales/commission.html", {
        "rows": rows, "sellers": sellers, "month": f"{y:04d}-{m:02d}", "period": start, "late": excl,
        "total": sum((d["amount"] for d in rows), profit.ZERO)})
