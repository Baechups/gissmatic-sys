"""Qty terjual per barang (v1.10.70): dari penjualan yang sudah dikonfirmasi (termasuk Transaksi Project);
draft & batal tidak dihitung. Dipakai kolom Terjual di daftar Stok dan panel Terjual di detail barang."""
import datetime as dt
from decimal import Decimal

from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

PERIODS = [("month", "Bulan ini"), ("year", "Tahun ini"), ("30d", "30 hari terakhir"), ("all", "Semua")]
DEFAULT = "year"


def start(period, today=None):
    """Tanggal awal periode (None = semua)."""
    today = today or timezone.localdate()
    return {"month": today.replace(day=1), "year": today.replace(month=1, day=1),
            "30d": today - dt.timedelta(days=29)}.get(period)


def label(period, today=None):
    today = today or timezone.localdate()
    return {"month": "Terjual bln ini", "year": f"Terjual {today.year}", "30d": "Terjual 30 hr"}.get(period, "Terjual")


def _lines(since=None):
    from sales.models import Sale, SaleLine
    qs = SaleLine.objects.filter(sale__status=Sale.CONFIRMED)
    return qs.filter(sale__date__gte=since) if since else qs


def annotate(qs, period):
    """Tambahkan `sold` (qty terjual periode itu, 0 bila tidak ada) ke queryset Product."""
    sub = (_lines(start(period)).filter(product=OuterRef("pk")).order_by().values("product")
           .annotate(s=Sum("qty")).values("s"))
    out = DecimalField(max_digits=18, decimal_places=3)
    return qs.annotate(sold=Coalesce(Subquery(sub, output_field=out), Value(Decimal("0")), output_field=out))


def summary(product, today=None):
    """{bulan ini, tahun ini, semua} untuk detail barang."""
    lines = _lines().filter(product=product)
    total = lambda since: lines.filter(sale__date__gte=since).aggregate(s=Sum("qty"))["s"] or Decimal("0")  # noqa: E731
    return {"month": total(start("month", today)), "year": total(start("year", today)),
            "all": lines.aggregate(s=Sum("qty"))["s"] or Decimal("0")}


CUSTOMER_PERIODS = [("month", "Bulan ini"), ("year", "Tahun ini"), ("all", "Semua")]


def by_customer(product, period, user):
    """Terjual ke pelanggan (v1.10.71): qty, jumlah transaksi, nilai (DPP baris) & transaksi terakhir per pelanggan,
    urut qty terbanyak. Penjualan dibatasi cabang user (`sales_scope`) seperti daftar penjualan."""
    from core.branchscope import sales_scope
    since = start(period)
    qs = sales_scope(user, _lines(since).filter(product=product), "sale__branch")
    rows = {}
    for ln in qs.values("qty", "line_total", "sale_id", "sale__number", "sale__date", "sale__kind",
                        "sale__customer_id", "sale__customer_name").order_by("sale__date", "sale_id"):
        r = rows.setdefault(ln["sale__customer_id"], {"name": ln["sale__customer_name"], "qty": Decimal("0"),
                                                       "amount": Decimal("0"), "sales": set()})
        r["qty"] += ln["qty"]
        r["amount"] += ln["line_total"] or 0
        r["sales"].add(ln["sale_id"])
        r.update(name=ln["sale__customer_name"] or r["name"], last_date=ln["sale__date"], last_id=ln["sale_id"],
                 last_number=ln["sale__number"], last_project=ln["sale__kind"] == "project")
    out = sorted(rows.values(), key=lambda r: (-r["qty"], r["name"] or ""))
    for r in out:
        r["n"] = len(r.pop("sales"))
    return out
