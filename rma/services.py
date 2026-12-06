"""Klaim garansi (RMA)."""
import datetime as dt

from django.db import transaction
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.models import CompanySetting

from .models import Claim, ClaimLog

FLOW = [Claim.RECEIVED, Claim.CHECKING, Claim.AT_PRINCIPAL, Claim.RETURNED, Claim.DONE]


def next_number(date):
    """RMA-2026-001 — urut per tahun."""
    prefix = f"RMA-{date:%Y}-"
    used = Claim.objects.filter(number__startswith=prefix).values_list("number", flat=True)
    n = max((int(x[len(prefix):]) for x in used if x[len(prefix):].isdigit()), default=0) + 1
    return f"{prefix}{n:03d}"


def add_months(d, months):
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year
    m += 1
    import calendar
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def lookup_serial(serial, product=None):
    """Cari asal SN dari surat jalan: (SerialNumber | None, garansi sampai)."""
    from delivery.models import SerialNumber
    qs = SerialNumber.objects.select_related("sale", "customer", "product").filter(serial__iexact=serial.strip())
    if product:
        qs = qs.filter(product=product)
    sn = qs.order_by("-is_active", "-delivered_on").first()
    if not sn:
        return None, None
    return sn, add_months(sn.delivered_on, CompanySetting.get().warranty_months)


@transaction.atomic
def create_claim(user, data):
    """data: date, customer, product, serial, qty, complaint, sale (opsional), principal."""
    complaint = (data.get("complaint") or "").strip()
    if len(complaint) < 3:
        raise BusinessError("Isi keluhan / kerusakan.")
    date = data.get("date") or timezone.localdate()
    sale, delivered, until = data.get("sale"), None, None
    if data.get("serial"):
        sn, until = lookup_serial(data["serial"], data.get("product"))
        if sn:
            sale = sale or sn.sale
            delivered = sn.delivered_on
    if sale and not delivered:
        from delivery.models import Delivery
        d = Delivery.objects.filter(sale=sale, is_void=False).order_by("date").first()
        if d:
            delivered = d.date
            until = add_months(d.date, CompanySetting.get().warranty_months)
    c = Claim.objects.create(
        number=next_number(date), date=date, customer=data["customer"], product=data["product"],
        serial=(data.get("serial") or "").strip(), qty=data.get("qty") or 1, sale=sale, delivered_on=delivered,
        warranty_until=until, complaint=complaint, principal=(data.get("principal") or "").strip(),
        branch=data.get("branch") or (sale.branch if sale else None) or getattr(user, "branch", None),
        sale_return=data.get("sale_return"), created_by=user)
    ClaimLog.objects.create(claim=c, status=c.status, note="Barang diterima dari pelanggan", created_by=user)
    audit.log(user, "klaim.buat", c, data={"barang": c.product.sku, "sn": c.serial})
    return c


def claim_from_return(user, ret, rl):
    """Barang rusak dari retur → klaim garansi otomatis (1 klaim per SN, atau 1 klaim untuk qty tanpa SN)."""
    base = {"date": ret.date, "customer": ret.customer, "product": rl.sale_line.product, "sale": ret.sale,
            "complaint": f"Retur {ret.number}: {ret.reason}", "sale_return": ret, "branch": ret.sale.branch}
    sns = rl.serial_list
    if sns:
        return [create_claim(user, {**base, "serial": s, "qty": 1}) for s in sns]
    return [create_claim(user, {**base, "qty": rl.qty})]


@transaction.atomic
def update_claim(user, claim_id, data):
    """Ubah status/isi klaim. data: status, principal, principal_ref, sent_on, result, new_serial, closed_on, note."""
    c = Claim.objects.select_for_update().get(pk=claim_id)
    old = c.status
    status = data.get("status") or c.status
    if status not in dict(Claim.STATUS_CHOICES):
        raise BusinessError("Status tidak dikenal.")
    for f in ("principal", "principal_ref", "new_serial", "notes"):
        if f in data:
            setattr(c, f, (data.get(f) or "").strip())
    for f in ("sent_on", "closed_on"):
        if data.get(f):
            setattr(c, f, data[f])
    if "result" in data:
        c.result = data.get("result") or ""
    if status == Claim.AT_PRINCIPAL and not c.sent_on:
        c.sent_on = timezone.localdate()
    if status in (Claim.RETURNED, Claim.DONE) and not c.result:
        raise BusinessError("Isi hasil klaim (diganti / diperbaiki / ditolak) sebelum menandai kembali / selesai.")
    if status == Claim.DONE and not c.closed_on:
        c.closed_on = timezone.localdate()
    if c.result == Claim.REPLACED and status in (Claim.RETURNED, Claim.DONE) and not c.new_serial and c.serial:
        raise BusinessError("Barang diganti baru: isi SN pengganti.")
    c.status = status
    c.save()
    note = (data.get("note") or "").strip()
    if status != old or note:
        ClaimLog.objects.create(claim=c, status=status, note=note[:255], created_by=user)
    if status == Claim.DONE and old != Claim.DONE and c.result == Claim.REPLACED and c.new_serial:
        _register_new_serial(c)
    audit.log(user, "klaim.ubah", c, data={"dari": old, "ke": status, "hasil": c.result})
    return c


def _register_new_serial(c):
    """SN pengganti dicatat di indeks garansi (garansi mengikuti tanggal kirim asal)."""
    from delivery.models import SerialNumber
    old = (SerialNumber.objects.filter(product=c.product, serial__iexact=c.serial).order_by("-delivered_on").first()
           if c.serial else None)
    if not old or SerialNumber.objects.filter(product=c.product, serial=c.new_serial, is_active=True).exists():
        return
    SerialNumber.objects.filter(pk=old.pk).update(is_active=False)
    SerialNumber.objects.create(serial=c.new_serial, product=c.product, delivery_line=old.delivery_line,
                                sale=old.sale, customer=old.customer, delivered_on=old.delivered_on)
