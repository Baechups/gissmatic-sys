"""Data dashboard gaya "Matrix": baris KPI, grafik arus penjualan 24 bulan, 4 kartu analisis."""
import datetime as dt
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.utils.translation import gettext as _

from .branchscope import sales_locked, sales_scope
from .money import sgd_expr
from .permissions import OWNER, can, user_roles

ZERO = Decimal("0")
BULAN = ["", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
BULAN_PANJANG = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September",
                 "Oktober", "November", "Desember"]


def short(v):
    """Nominal ringkas → (angka, satuan): 1,250,000 → ("1.25", "M")."""
    v = float(v or 0)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            x = v / div
            s = f"{x:,.2f}" if abs(x) < 10 else f"{x:,.1f}" if abs(x) < 100 else f"{x:,.0f}"
            return (s.rstrip("0").rstrip(".") if "." in s else s), suf
    s = f"{v:,.2f}"
    return (s[:-3] if s.endswith(".00") else s), ""


def _months(today, n):
    out, y, m = [], today.year, today.month
    for _ in range(n):
        out.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out[::-1]


def _month_end(y, m):
    return (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))


def _pct(part, whole):
    return round(float(part) / float(whole) * 100, 1) if whole else None


def series(confirmed, payments, today, n=24):
    """Per bulan: penjualan, pembayaran masuk, piutang di akhir bulan, jumlah transaksi."""
    months = _months(today, n)
    start = dt.date(*months[0], 1)
    srows = {(r["date__year"], r["date__month"]): r for r in confirmed.filter(date__gte=start)
             .values("date__year", "date__month").annotate(t=Sum(sgd_expr("total")), c=Count("id"))}
    prow = {(r["date__year"], r["date__month"]): r["t"] for r in payments.filter(date__gte=start)
            .exclude(method__in=_non_cash()).values("date__year", "date__month").annotate(t=Sum(sgd_expr("amount", "sale__")))}
    # piutang awal = semua penjualan sebelum periode − semua pembayaran (termasuk retur/kredit) sebelum periode
    open_ = ((confirmed.filter(date__lt=start).aggregate(t=Sum(sgd_expr("total")))["t"] or ZERO)
             - (payments.filter(date__lt=start).aggregate(t=Sum(sgd_expr("amount", "sale__")))["t"] or ZERO))
    allpay = {(r["date__year"], r["date__month"]): r["t"] for r in payments.filter(date__gte=start)
              .values("date__year", "date__month").annotate(t=Sum(sgd_expr("amount", "sale__")))}
    out = []
    for y, m in months:
        s = srows.get((y, m), {})
        open_ += (s.get("t") or ZERO) - (allpay.get((y, m)) or ZERO)
        out.append({"label": _(BULAN[m]) + (f" {str(y)[2:]}" if m == 1 or not out else ""),
                    "title": f"{_(BULAN_PANJANG[m])} {y}", "sales": float(s.get("t") or 0),
                    "paid": float(prow.get((y, m)) or 0), "receivable": float(max(open_, ZERO)),
                    "count": s.get("c") or 0})
    return out


HARI = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]
HARI_PANJANG = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def _juta(v):
    """Label batang dalam ribu: 86,400 → "86", 2,460 → "2.5", 0 → ""."""
    x = float(v or 0) / 1e3
    if not x:
        return ""
    return f"{x:.0f}" if x >= 10 else f"{x:.1f}"


def daily(confirmed, today, n=14):
    """Widget "Penjualan harian" (v1.10.80): hari ini vs kemarin + batang n hari terakhir (penjualan dikonfirmasi)."""
    start = today - dt.timedelta(days=n - 1)
    rows = {r["date"]: r for r in confirmed.filter(date__gte=start, date__lte=today)
            .values("date").annotate(t=Sum(sgd_expr("total")), c=Count("id"))}
    days = []
    for i in range(n):
        d = start + dt.timedelta(days=i)
        r = rows.get(d, {})
        days.append({"date": d, "day": _(HARI[d.weekday()]), "value": r.get("t") or ZERO, "count": r.get("c") or 0,
                     "now": d == today})
    top = max((x["value"] for x in days), default=ZERO)
    for x in days:
        x["h"] = max(round(float(x["value"]) / float(top) * 100), 3) if top and x["value"] else 0
        x["mil"] = _juta(x["value"])
    cur, prev = days[-1], days[-2]
    work = [x for x in days if x["date"].weekday() != 6]            # hari kerja = Senin–Sabtu
    best = max(days, key=lambda x: x["value"])
    return {"days": days, "num": short(cur["value"]), "count": cur["count"],
            "today": f"{_(HARI_PANJANG[today.weekday()])}, {today.day} {_(BULAN[today.month])}",
            "iso": today.isoformat(), "prev": short(prev["value"]),
            "delta": _pct(cur["value"] - prev["value"], prev["value"]),
            "avg": short(sum((x["value"] for x in work), ZERO) / len(work)) if work else short(0),
            "best": ({"num": short(best["value"]), "label": f"{best['day']} {best['date'].day} {_(BULAN[best['date'].month])}"}
                     if best["value"] else None)}


def by_branch(qs):
    """Pecahan per cabang untuk kartu penjualan Owner (v1.10.111): semua cabang tampil walau nol; penjualan tanpa
    cabang (bila ada) jadi baris "Tanpa cabang"."""
    from .models import Branch
    rows = {r["branch"]: r for r in qs.values("branch").annotate(t=Sum(sgd_expr("total")), c=Count("id"))}
    whole = sum((r["t"] or ZERO for r in rows.values()), ZERO)
    names = [(b.pk, b.name) for b in Branch.objects.order_by("name")]
    if None in rows:
        names.append((None, _("Tanpa cabang")))
    return [{"id": pk, "name": name, "num": short(rows.get(pk, {}).get("t") or 0),
             "count": rows.get(pk, {}).get("c") or 0, "pct": _pct(rows.get(pk, {}).get("t") or ZERO, whole)}
            for pk, name in names]


def _non_cash():
    from sales.models import Payment
    return Payment.NON_CASH


def top_customers(confirmed, today, n=8):
    """Konsentrasi pelanggan 12 bulan: porsi omzet tiap pelanggan teratas + kumulatif."""
    start = dt.date(*_months(today, 12)[0], 1)
    qs = confirmed.filter(date__gte=start)
    whole = qs.aggregate(t=Sum(sgd_expr("total")))["t"] or ZERO
    rows = list(qs.values("customer_name").annotate(t=Sum(sgd_expr("total"))).order_by("-t")[:n])
    cum, out = 0.0, []
    for r in rows:
        share = _pct(r["t"], whole) or 0
        cum += share
        out.append({"name": r["customer_name"], "value": r["t"], "share": share, "cum": round(cum, 1)})
    return {"rows": out, "total": whole, "top_share": out[min(2, len(out) - 1)]["cum"] if out else 0}


def aging(scoped):
    from sales import receivables as ar
    b = ar.summarize(ar.items(scoped))
    whole = b["total"]
    colors = {"noinv": "#bbbbcf", "current": "#519e60", "d30": "#e0a03a", "d60": "#d9622b", "d90": "#ca0f44"}
    return {"total": whole, "rows": [{"key": k, "label": lbl, "value": b[k], "pct": _pct(b[k], whole) or 0,
                                      "color": colors[k]} for k, lbl in ar.BUCKETS]}


def by_category(confirmed, today, n=6):
    """Penjualan 12 bulan per kategori barang (DPP baris)."""
    from sales.models import SaleLine
    start = dt.date(*_months(today, 12)[0], 1)
    rows = list(SaleLine.objects.filter(sale__in=confirmed.filter(date__gte=start))
                .values("product__category__name").annotate(t=Sum(sgd_expr("line_total", "sale__"))).order_by("-t"))
    whole = sum((r["t"] or ZERO for r in rows), ZERO)
    top, rest = rows[:n], rows[n:]
    out = [{"name": r["product__category__name"] or _("Tanpa kategori"), "value": r["t"], "pct": _pct(r["t"], whole) or 0}
           for r in top]
    if rest:
        t = sum((r["t"] or ZERO for r in rest), ZERO)
        out.append({"name": _("Lainnya"), "value": t, "pct": _pct(t, whole) or 0})
    return {"rows": out, "total": whole}


def cash_out(user, today):
    """Pengeluaran kas bulan ini per kategori (tanpa transfer antar kas)."""
    from finance.models import CashEntry
    from finance.views import _branches
    qs = CashEntry.objects.filter(is_void=False, date__year=today.year, date__month=today.month, amount_out__gt=0,
                                  branch__in=_branches(user)).exclude(category="transfer")
    rows = list(qs.values("category").annotate(t=Sum("amount_out")).order_by("-t"))
    whole = sum((r["t"] for r in rows), ZERO)
    return {"total": whole, "rows": [{"name": CashEntry.CATEGORY_LABELS.get(r["category"], r["category"]),
                                      "value": r["t"], "pct": _pct(r["t"], whole) or 0} for r in rows[:7]]}


def low_stock(user):
    """Stok rendah di dashboard (v1.10.108): seperti angka penjualan, user yang dikunci cabang (Sales, Gudang, Finance
    biasa) hanya melihat gudang cabangnya."""
    from inventory.services import low_stock_levels

    qs = low_stock_levels()
    if sales_locked(user):
        qs = qs.filter(warehouse__branch_id=user.branch_id) if user.branch_id else qs.none()
    return qs


def build(user, today):
    from sales.models import Payment, Sale, item_q
    mine = sales_scope(user, Sale.objects.items())          # Transaksi Project tidak ikut dashboard (v1.10.19)
    confirmed = mine.filter(status=Sale.CONFIRMED)
    payments = sales_scope(user, Payment.objects.filter(item_q("sale__"), is_void=False, sale__status=Sale.CONFIRMED),
                           "sale__branch")
    ser = series(confirmed, payments, today)
    cur, prev = ser[-1], ser[-2]
    open_ = confirmed.filter(~Q(payment_status=Sale.PAID))
    recv = open_.aggregate(t=Sum(sgd_expr(F("total") - F("amount_paid"))), n=Count("id"))
    from sales.receivables import due_by_due_date      # per invoice terlama yang belum lunas (v1.10.61)
    t, n = due_by_due_date(open_, today, hi=today - dt.timedelta(days=1))
    late = {"t": t, "n": n}
    t, n = due_by_due_date(open_, today, lo=today, hi=today + dt.timedelta(days=7))
    soon = {"t": t, "n": n}

    def kpi(label, value, badge=None, tone="", href=None, money=True, unit=""):
        num, suf = short(value) if money else (value, unit)
        return {"label": label, "num": num, "unit": suf, "badge": badge, "tone": tone, "href": href}

    # 3 kartu bawaan dashboard ringkas (v1.10.65) + grafik batang kecil 12 bulan
    def spark(key):
        vals = [r[key] for r in ser[-12:]]
        top = max(vals) or 1
        return [max(round(v / top * 100), 12) if v else 0 for v in vals]

    delta = _pct(cur["sales"] - prev["sales"], prev["sales"])
    paid_n = payments.filter(date__year=today.year, date__month=today.month).exclude(method__in=_non_cash()).count()
    cards = {
        "sales": {"num": short(cur["sales"]), "delta": delta, "count": cur["count"], "spark": spark("sales"),
                  "prev": _(BULAN_PANJANG[(today.month - 2) % 12 + 1])},
        "paid": {"num": short(cur["paid"]), "pct": _pct(cur["paid"], cur["sales"]), "count": paid_n,
                 "spark": spark("paid")},
        "recv": {"num": short(recv["t"] or 0), "count": recv["n"], "late": short(late["t"] or 0), "late_n": late["n"]},
    }
    kpis = [   # widget "Angka lain"
        kpi(_("Lewat jatuh tempo"), late["t"] or 0, f"{late['n']} trx" if late["n"] else _("aman"),
            "down" if late["n"] else "up", "receivable_list"),
        kpi(_("Jatuh tempo 7 hari"), soon["t"] or 0, f"{soon['n']} inv" if soon["n"] else None, "", "reminders"),
    ]
    if can(user, "reports.profit"):
        from sales import profit
        t = profit.total(profit.line_rows(profit.confirmed_sales(
            mine.filter(date__year=today.year, date__month=today.month))))
        kpis.append(kpi(_("Margin laba kotor"), f"{t['margin']:.0f}" if t["margin"] is not None else "–",
                        "Owner", "", "profit_report", money=False, unit="%"))
    else:
        n = low_stock(user).count()
        kpis.append(kpi(_("Stok rendah"), n, _("cek") if n else _("aman"), "down" if n else "up", "low_stock",
                        money=False, unit=_("barang")))

    ctx = {"mx_cards": cards, "mx_kpis": kpis, "mx_series": ser, "mx_cust": top_customers(confirmed, today),
           "mx_aging": aging(mine), "mx_cat": by_category(confirmed, today), "mx_daily": daily(confirmed, today)}
    if OWNER in user_roles(user):                         # v1.10.111: pecahan per cabang, hanya Owner
        cards["sales"]["branches"] = by_branch(confirmed.filter(date__year=today.year, date__month=today.month))
        ctx["mx_daily"]["branches"] = by_branch(confirmed.filter(date=today))
    if can(user, "finance.manage"):
        ctx["mx_cash"] = cash_out(user, today)
    return ctx
