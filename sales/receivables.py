"""Piutang pelanggan: umur piutang (aging), kartu piutang per pelanggan, dan pengingat jatuh tempo (v1.9.93)."""
import datetime as dt
from decimal import Decimal

from django.utils import timezone

from core.branchscope import sales_scope
from core.money import to_sgd
from core.permissions import ADMIN, FINANCE, OWNER, user_roles

from .models import Sale

ZERO = Decimal("0")
# (kode, label) urut dari yang paling aman ke paling telat
BUCKETS = [("noinv", "Belum invoice"), ("current", "Belum jatuh tempo"), ("d30", "Telat 1–30 hari"),
           ("d60", "Telat 31–60 hari"), ("d90", "Telat > 60 hari")]
REMIND_BEFORE = 3       # H-3 sebelum jatuh tempo
REMIND_EVERY = 7        # selama telat: diingatkan tiap 7 hari


def open_sales(qs=None):
    """Penjualan terkonfirmasi yang masih punya sisa tagihan."""
    from django.db.models import Prefetch
    from invoicing.models import Invoice
    qs = Sale.objects.items() if qs is None else qs
    # v1.10.105: dipanggil di setiap halaman (lonceng piutang) — tanda tangan/stempel (gambar base64) tidak ikut dimuat
    return (qs.filter(status=Sale.CONFIRMED, kind=Sale.ITEM).exclude(payment_status=Sale.PAID)
            .select_related("customer", "salesperson", "branch").defer("salesperson__signature_data")
            .prefetch_related(Prefetch("invoices", queryset=Invoice.objects.defer("company_snapshot")))
            .order_by("date", "id"))


def due_by_due_date(qs, today, lo=None, hi=None):
    """Penjualan belum lunas yang jatuh tempo invoice terlama belum lunasnya di antara lo..hi → (jumlah sisa, banyak).
    Invoice per surat jalan (v1.10.61): satu penjualan bisa punya beberapa invoice, jadi dihitung per penjualan."""
    total, n = ZERO, 0
    for s in open_sales(qs):
        inv = s.open_invoice
        if inv and (lo is None or inv.due_date >= lo) and (hi is None or inv.due_date <= hi):
            total += to_sgd(s.total - s.amount_paid, s.currency, s.sgd_rate)      # gabungan lintas mata uang → S$
            n += 1
    return total, n


def item(s, today=None):
    """Satu baris piutang: penjualan + invoice (terlama yang belum lunas) + umur."""
    today = today or timezone.localdate()
    inv = s.open_invoice
    due = inv.due_date if inv else None
    days = (today - due).days if due else None          # >0 = telat, ≤0 = belum jatuh tempo
    if not inv:
        bucket = "noinv"
    elif days <= 0:
        bucket = "current"
    elif days <= 30:
        bucket = "d30"
    elif days <= 60:
        bucket = "d60"
    else:
        bucket = "d90"
    bal = s.total - s.amount_paid               # dalam mata uang penjualan (S$ / €)
    return {"sale": s, "invoice": inv, "due": due, "days": days, "bucket": bucket,
            "balance": bal, "balance_sgd": to_sgd(bal, s.currency, s.sgd_rate), "remind": remind_today(days)}


def remind_today(days):
    """Diingatkan hari ini? H-3 s/d hari H, lalu tiap 7 hari selama telat."""
    if days is None:
        return False
    return -REMIND_BEFORE <= days <= 0 or (days > 0 and days % REMIND_EVERY == 0)


def items(qs=None, today=None):
    today = today or timezone.localdate()
    return [item(s, today) for s in open_sales(qs)]


def empty_buckets():
    return {k: ZERO for k, _ in BUCKETS}


def summarize(rows, key="balance_sgd"):
    """Ringkasan umur piutang. Lintas pelanggan = S$ (key "balance_sgd"); satu pelanggan = mata uang
    pelanggan itu (key "balance")."""
    b = empty_buckets()
    for r in rows:
        b[r["bucket"]] += r[key]
    b["total"] = sum((r[key] for r in rows), ZERO)
    return b


def by_customer(rows):
    """[{customer, buckets..., total, oldest}] urut dari piutang terbesar."""
    out = {}
    for r in rows:
        c = r["sale"].customer
        d = out.setdefault(c.pk, {"customer": c, **empty_buckets(), "total": ZERO, "total_sgd": ZERO, "n": 0, "late": 0})
        d[r["bucket"]] += r["balance"]          # per pelanggan: mata uang pelanggan itu
        d["total"] += r["balance"]
        d["total_sgd"] += r["balance_sgd"]
        d["n"] += 1
        d["late"] = max(d["late"], r["days"] or 0)
    return sorted(out.values(), key=lambda d: -d["total_sgd"])


def reminder_scope(user):
    """Penjualan yang pengingat piutangnya ditujukan ke user ini: Owner/Admin/Finance = semua di cabangnya
    (sesuai batas cabang), Sales = transaksi miliknya sendiri. Selain itu: tidak ada."""
    r = user_roles(user)
    qs = sales_scope(user, Sale.objects.items())
    if user.is_superuser or {OWNER, ADMIN, FINANCE} & r:
        return qs
    if "sales" in r:
        return qs.filter(salesperson=user)
    return qs.none()


def reminders(user, today=None):
    """Semua piutang yang sudah ber-invoice dan jatuh tempo ≤ 3 hari lagi atau sudah telat (terbaru di atas)."""
    today = today or timezone.localdate()
    from invoicing.models import Invoice
    qs = reminder_scope(user).filter(pk__in=Invoice.objects.filter(
        due_date__lte=today + dt.timedelta(days=REMIND_BEFORE)).values("sale_id"))
    rows = [r for r in items(qs, today) if r["due"] and r["due"] <= today + dt.timedelta(days=REMIND_BEFORE)]
    return sorted(rows, key=lambda r: (not r["remind"], -(r["days"] or 0)))


def reminder_count(user):
    """Jumlah pengingat hari ini (badge lonceng)."""
    return sum(1 for r in reminders(user) if r["remind"])


def statement(customer, scope_qs, today=None):
    """Kartu piutang pelanggan: invoice/penjualan yang masih terbuka + ringkasan umur."""
    rows = items(scope_qs.filter(customer=customer), today)
    return rows, summarize(rows, key="balance")
