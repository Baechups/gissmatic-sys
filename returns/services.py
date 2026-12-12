"""Retur penjualan: stok kembali (barang bagus), nota kredit (potong tagihan / saldo kredit / refund),
barang rusak langsung jadi klaim garansi."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.money import format_money, round_money, to_sgd
from inventory.models import StockMovement
from inventory.services import apply_movement
from sales.models import Payment, Sale

from .models import SaleReturn, SaleReturnLine

ZERO = Decimal("0")
ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"]


def next_number(date):
    """NK/2026/X/001 — urut per tahun."""
    prefix = f"NK/{date:%Y}/"
    used = SaleReturn.objects.filter(number__startswith=prefix).values_list("number", flat=True)
    n = max((int(x.rsplit("/", 1)[1]) for x in used if x.rsplit("/", 1)[1].isdigit()), default=0) + 1
    return f"{prefix}{ROMAN[date.month]}/{n:03d}"


def returned_map(sale, exclude=None):
    """{sale_line_id: qty sudah diretur (nota kredit aktif)}"""
    qs = SaleReturnLine.objects.filter(sale_line__sale=sale, ret__status=SaleReturn.ACTIVE)
    if exclude:
        qs = qs.exclude(ret=exclude)
    return {r["sale_line_id"]: r["q"] for r in qs.values("sale_line_id").annotate(q=Sum("qty"))}


def returnable(sale):
    """[(sale_line, maks qty retur)] — barang: yang sudah dikirim (SJ aktif); jasa: qty pesanan."""
    from delivery.services import delivered_map
    sent = delivered_map(sale)
    back = returned_map(sale)
    out = []
    for l in sale.lines.select_related("product"):
        base = l.qty if sale.service_only else (sent.get(l.pk) or ZERO)
        out.append((l, max(base - (back.get(l.pk) or ZERO), ZERO)))
    return out


def line_value(sale, line, qty):
    """Nilai retur per baris termasuk bagian GST/ongkir (proporsional terhadap total penjualan)."""
    lines_total = sum((l.line_total for l in sale.lines.all()), ZERO)
    factor = (sale.total / lines_total) if lines_total else Decimal("1")
    return round_money(line.line_total / line.qty * qty * factor)


def customer_credit(customer):
    """Saldo kredit pelanggan = nota kredit 'saldo kredit' aktif − pembayaran yang memakai saldo kredit."""
    got = (SaleReturn.objects.filter(customer=customer, status=SaleReturn.ACTIVE, settlement=SaleReturn.CREDIT)
           .aggregate(s=Sum("amount"))["s"] or ZERO)
    used = (Payment.objects.filter(sale__customer=customer, is_void=False, method=Payment.CREDIT)
            .aggregate(s=Sum("amount"))["s"] or ZERO)
    return got - used


@transaction.atomic
def create_return(user, sale_id, header, lines):
    """header: date, warehouse, reason, settlement, book (refund). lines: [{sale_line, qty, condition, serial_numbers}]"""
    from sales.services import _refresh_paid
    sale = Sale.objects.select_for_update().get(pk=sale_id)
    if sale.status != Sale.CONFIRMED:
        raise BusinessError("Retur hanya untuk penjualan yang sudah dikonfirmasi.")
    reason = (header.get("reason") or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan retur wajib diisi (minimal 5 karakter).")
    date = header.get("date") or timezone.localdate()
    if date > timezone.localdate():
        raise BusinessError("Tanggal retur tidak boleh di masa depan.")
    settlement = header.get("settlement")
    if settlement not in dict(SaleReturn.SETTLE_CHOICES):
        raise BusinessError("Pilih penyelesaian nota kredit.")
    limits = {l.pk: (l, mx) for l, mx in returnable(sale)}
    picked = [x for x in lines if x.get("qty") and x["qty"] > 0]
    if not picked:
        raise BusinessError("Isi qty retur minimal satu barang.")
    total = ZERO
    for x in picked:
        l, mx = limits.get(x["sale_line"].pk, (None, ZERO))
        if l is None or x["qty"] > mx:
            raise BusinessError(f"Qty retur {x['sale_line'].product_sku} melebihi yang bisa diretur ({mx:g}).")
        x["amount"] = line_value(sale, l, x["qty"])
        total += x["amount"]
    if settlement == SaleReturn.DEDUCT and total > sale.balance_due:
        raise BusinessError(f"Nilai retur {format_money(total, currency=sale.currency)} melebihi sisa tagihan {format_money(sale.balance_due, currency=sale.currency)}. "
                            "Pilih Saldo kredit atau Refund.".replace(",", "."))
    ret = SaleReturn.objects.create(number=next_number(date), date=date, sale=sale, customer=sale.customer,
                                    warehouse=header["warehouse"], reason=reason, settlement=settlement,
                                    amount=total, created_by=user)
    for x in picked:
        rl = SaleReturnLine.objects.create(ret=ret, sale_line=x["sale_line"], qty=x["qty"], amount=x["amount"],
                                           condition=x.get("condition") or SaleReturnLine.GOOD,
                                           serial_numbers=(x.get("serial_numbers") or "").strip())
        p = rl.sale_line.product
        if rl.condition == SaleReturnLine.GOOD and p.track_stock:
            apply_movement(p, ret.warehouse, rl.qty, StockMovement.RETURN, user, reference=ret.number,
                           reason=f"Retur {sale.number}: {reason}"[:500], sale_line=rl.sale_line)
        _release_serials(rl)
        if rl.condition == SaleReturnLine.DAMAGED:
            from rma.services import claim_from_return
            claim_from_return(user, ret, rl)
    if settlement == SaleReturn.DEDUCT and total > 0:
        ret.payment = Payment.objects.create(sale=sale, date=date, amount=total, method=Payment.RETUR,
                                             reference=ret.number, notes="Nota kredit retur", created_by=user)
        _refresh_paid(sale)
    elif settlement == SaleReturn.REFUND and total > 0:
        if not sale.branch_id:
            raise BusinessError("Penjualan ini belum punya cabang — refund kas tidak bisa dicatat.")
        from finance.services import add_cash
        ret.cash_entry = add_cash(user, {"branch": sale.branch, "book": header.get("book") or "besar", "date": date,
                                         "description": f"Refund retur {ret.number} — {sale.customer_name}",
                                         "category": "lain", "reference": ret.number,
                                         # buku kas dalam S$: refund penjualan EUR dicatat setara S$ (kurs penjualan)
                                         "amount_out": to_sgd(total, sale.currency, sale.sgd_rate)})
    ret.save(update_fields=["payment", "cash_entry"])
    audit.log(user, "retur.buat", ret, data={"penjualan": sale.number, "nilai": total, "penyelesaian": settlement})
    return ret


def _release_serials(rl):
    """SN yang diretur tidak lagi tercatat di pelanggan (bisa dijual lagi)."""
    from delivery.models import SerialNumber
    sns = rl.serial_list
    if sns:
        SerialNumber.objects.filter(product=rl.sale_line.product, serial__in=sns, is_active=True,
                                    sale=rl.ret.sale).update(is_active=False)


@transaction.atomic
def cancel_return(user, ret_id, reason):
    from sales.services import _refresh_paid
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan wajib diisi (minimal 5 karakter).")
    ret = SaleReturn.objects.select_for_update().get(pk=ret_id)
    if not ret.is_active:
        return ret, False
    sale = Sale.objects.select_for_update().get(pk=ret.sale_id)
    if ret.settlement == SaleReturn.CREDIT and customer_credit(ret.customer) < ret.amount:
        raise BusinessError("Saldo kredit dari nota ini sudah terpakai untuk pembayaran. Void pembayaran itu dulu.")
    if ret.claims.exclude(status="received").exists():
        raise BusinessError("Klaim garansi dari retur ini sudah diproses — tidak bisa dibatalkan.")
    for rl in ret.lines.select_related("sale_line__product"):
        p = rl.sale_line.product
        if rl.condition == SaleReturnLine.GOOD and p.track_stock:
            apply_movement(p, ret.warehouse, -rl.qty, StockMovement.RETURN_VOID, user, reference=ret.number,
                           reason=f"Batal retur: {reason}"[:500], sale_line=rl.sale_line)
    ret.claims.all().delete()
    if ret.payment_id:
        Payment.objects.filter(pk=ret.payment_id).update(is_void=True, void_reason=f"Nota kredit batal: {reason}",
                                                          voided_by=user, voided_at=timezone.now())
        _refresh_paid(sale)
    if ret.cash_entry_id:
        from finance.models import CashEntry
        CashEntry.objects.filter(pk=ret.cash_entry_id).update(is_void=True, void_reason="Nota kredit batal",
                                                              voided_by=user, voided_at=timezone.now())
    ret.status = SaleReturn.CANCELLED
    ret.cancel_reason = reason
    ret.cancelled_by = user
    ret.cancelled_at = timezone.now()
    ret.save(update_fields=["status", "cancel_reason", "cancelled_by", "cancelled_at"])
    audit.log(user, "retur.batal", ret, reason=reason)
    return ret, True
