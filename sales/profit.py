"""Laba kotor & komisi sales (khusus Owner) — v1.9.96.

HPP per barang = harga beli dari PO supplier (Finance → Buat PO) terakhir pada/sebelum tanggal penjualan;
bila belum ada PO sebelum tanggal itu, dipakai PO paling awal. Barang stok tanpa PO = "HPP belum ada" (tidak dihitung
marginnya). Barang non-stok (jasa) HPP 0. Qty yang diretur (nota kredit aktif) dikeluarkan dari penjualan & HPP.
"""
import bisect
from decimal import Decimal

from django.db.models import Sum

from core.money import to_sgd

from .models import Payment, Sale, item_q

ZERO = Decimal("0")
GROUPS = [("sale", "Transaksi"), ("salesperson", "Sales"), ("branch", "Cabang"), ("category", "Kategori / brand"),
          ("customer", "Pelanggan")]


class Costs:
    """Tabel harga beli per barang dari PO supplier aktif."""

    def __init__(self):
        from finance.models import SupplierPO, SupplierPOLine
        self.by_product = {}
        rows = (SupplierPOLine.objects.filter(po__status=SupplierPO.OPEN, product__isnull=False, unit_price__gt=0)
                .order_by("product_id", "po__date", "po_id").values_list("product_id", "po__date", "unit_price"))
        for pid, d, price in rows:
            self.by_product.setdefault(pid, ([], []))
            self.by_product[pid][0].append(d)
            self.by_product[pid][1].append(price)

    def get(self, product_id, date):
        t = self.by_product.get(product_id)
        if not t:
            return None
        i = bisect.bisect_right(t[0], date)
        return t[1][i - 1] if i else t[1][0]


def returned_qty():
    from returns.models import SaleReturn, SaleReturnLine
    rows = (SaleReturnLine.objects.filter(ret__status=SaleReturn.ACTIVE).values("sale_line_id")
            .annotate(q=Sum("qty")))
    return {r["sale_line_id"]: r["q"] for r in rows}


def line_rows(sales, costs=None):
    """Satu baris per baris penjualan: revenue (DPP baris), cost, missing (DPP tanpa HPP)."""
    costs = costs or Costs()
    back = returned_qty()
    out = []
    for s in sales:
        for l in s.lines.all():
            q = l.qty - (back.get(l.pk) or ZERO)
            if q <= 0:
                continue
            rev = l.line_total / l.qty * q
            if s.currency != "SGD":             # laba & komisi dihitung dalam S$ (HPP dari PO supplier = S$)
                rev = rev * (s.sgd_rate or ZERO)
            if not l.product.track_stock:
                cost = ZERO
            else:
                unit = costs.get(l.product_id, s.date)
                cost = None if unit is None else unit * q
            out.append({"sale": s, "line": l, "qty": q, "revenue": rev, "cost": cost})
    return out


def _key(r, group):
    s = r["sale"]
    if group == "sale":
        return s.pk, s.number
    if group == "salesperson":
        return s.salesperson_id, s.salesperson.display_name if s.salesperson else "(tanpa sales)"
    if group == "branch":
        return s.branch_id, s.branch.name if s.branch else "(tanpa cabang)"
    if group == "category":
        c = r["line"].product.category
        return (c.pk, c.name) if c else (None, "(tanpa kategori)")
    return s.customer_id, s.customer_name


def summarize(lines, group="salesperson"):
    out = {}
    for r in lines:
        k, label = _key(r, group)
        d = out.setdefault(k, {"key": k, "label": label, "revenue": ZERO, "cost": ZERO, "known": ZERO,
                               "missing": ZERO, "sale": r["sale"] if group == "sale" else None})
        d["revenue"] += r["revenue"]
        if r["cost"] is None:
            d["missing"] += r["revenue"]
        else:
            d["known"] += r["revenue"]
            d["cost"] += r["cost"]
    rows = sorted(out.values(), key=lambda d: -d["revenue"])
    for d in rows:
        _finish(d)
    return rows


def _finish(d):
    d["profit"] = d["known"] - d["cost"]
    d["margin"] = (d["profit"] / d["known"] * 100) if d["known"] else None
    return d


def total(lines):
    d = {"revenue": ZERO, "cost": ZERO, "known": ZERO, "missing": ZERO}
    for r in lines:
        d["revenue"] += r["revenue"]
        if r["cost"] is None:
            d["missing"] += r["revenue"]
        else:
            d["known"] += r["revenue"]
            d["cost"] += r["cost"]
    return _finish(d)


def confirmed_sales(qs):
    return (qs.filter(status=Sale.CONFIRMED)
            .select_related("salesperson", "branch", "customer")
            .prefetch_related("lines__product__category"))


# ------------------------------------------------------------------ komisi

def commission(start, end, exclude_late_days=90):
    """Komisi per sales dari pembayaran (uang masuk) dalam periode.
    Basis per pembayaran = porsi pembayaran (nominal / total penjualan) × DPP atau × laba kotor penjualan itu."""
    from accounts.models import User
    pays = list(Payment.objects.filter(item_q("sale__"), is_void=False, date__range=(start, end), sale__status=Sale.CONFIRMED,
                                       sale__salesperson__isnull=False).exclude(method__in=Payment.NON_CASH)
                .select_related("sale", "sale__salesperson").prefetch_related("sale__invoices"))
    sale_ids = {p.sale_id for p in pays}
    sales = list(confirmed_sales(Sale.objects.filter(pk__in=sale_ids)))
    per_sale = {s.pk: total(line_rows([s])) for s in sales}
    out = {}
    for p in pays:
        s = p.sale
        u = s.salesperson
        d = out.setdefault(u.pk, {"user": u, "paid": ZERO, "revenue": ZERO, "profit": ZERO, "excluded": ZERO,
                                  "n": 0, "missing": ZERO})
        late = None
        inv = getattr(s, "invoice", None)
        if inv and inv.due_date:
            late = (p.date - inv.due_date).days
        if exclude_late_days and late is not None and late > exclude_late_days:
            d["excluded"] += to_sgd(p.amount, s.currency, s.sgd_rate)
            continue
        frac = p.amount / s.total if s.total else ZERO
        t = per_sale[s.pk]
        d["paid"] += to_sgd(p.amount, s.currency, s.sgd_rate)
        d["revenue"] += t["revenue"] * frac
        d["profit"] += t["profit"] * frac
        d["missing"] += t["missing"] * frac
        d["n"] += 1
    for u in User.objects.filter(is_active=True, commission_rate__isnull=False).exclude(pk__in=out.keys()):
        out[u.pk] = {"user": u, "paid": ZERO, "revenue": ZERO, "profit": ZERO, "excluded": ZERO, "n": 0, "missing": ZERO}
    rows = sorted(out.values(), key=lambda d: -d["paid"])
    for d in rows:
        u = d["user"]
        rate = u.commission_rate or ZERO
        base = d["revenue"] if u.commission_basis == "revenue" else d["profit"]
        d["rate"], d["basis"], d["base"] = rate, u.commission_basis, base
        d["amount"] = (base * rate / 100).quantize(Decimal("1")) if rate else ZERO
    return rows
