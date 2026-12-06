"""Booking stok dari penawaran (cadangkan stok tanpa mengubah stok fisik).

Booking aktif = belum dilepas DAN (sudah tertaut penjualan yang belum batal ATAU berlaku s/d ≥ hari ini).
Stok tersedia = stok gudang − booking aktif. Booking lepas: penawaran ditolak/dihapus, penjualan batal,
lewat berlaku s/d (otomatis, tanpa tertaut penjualan), barang dikirim lewat surat jalan, atau dilepas manual."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.money import round_qty

from .models import StockBooking, StockLevel

ZERO = Decimal("0")


def active(today=None):
    today = today or timezone.localdate()
    return StockBooking.objects.filter(released_at__isnull=True).filter(
        Q(sale__isnull=False) & ~Q(sale__status="cancelled") | Q(sale__isnull=True, valid_until__gte=today))


def booked_map(products=None, warehouses=None, exclude_quotation=None):
    """{(product_id, warehouse_id): qty dibooking (aktif)}."""
    qs = active()
    if products is not None:
        qs = qs.filter(product__in=products)
    if warehouses is not None:
        qs = qs.filter(warehouse__in=warehouses)
    if exclude_quotation is not None:
        qs = qs.exclude(quotation=exclude_quotation)
    return {(r["product_id"], r["warehouse_id"]): r["q"]
            for r in qs.values("product_id", "warehouse_id").annotate(q=Sum("qty"))}


def for_quotation(q):
    return active().filter(quotation=q).select_related("product", "warehouse")


def plan(q, warehouse):
    """Baris penawaran yang bisa dibooking di gudang ini: [{line, product, qty, stock, other, available, current}]."""
    lines = [l for l in q.lines.select_related("product") if l.product_id and l.product.track_stock]
    products = {l.product_id: l.product for l in lines}
    stock = dict(StockLevel.objects.filter(warehouse=warehouse, product_id__in=products)
                 .values_list("product_id", "qty"))
    other = booked_map(products.values(), [warehouse], exclude_quotation=q)
    mine = {(b.product_id, b.warehouse_id): b.qty for b in for_quotation(q)}
    need = defaultdict(lambda: ZERO)
    for l in lines:
        need[l.product_id] += l.qty
    out, seen = [], set()
    for l in lines:
        p = l.product
        if p.pk in seen:
            continue
        seen.add(p.pk)
        st = stock.get(p.pk, ZERO)
        oth = other.get((p.pk, warehouse.pk), ZERO)
        avail = max(st - oth, ZERO)
        cur = mine.get((p.pk, warehouse.pk))
        out.append({"line": l, "product": p, "qty": need[p.pk], "stock": st, "other": oth,
                    "available": avail, "current": cur,
                    "default": cur if cur is not None else min(need[p.pk], avail)})
    return out


@transaction.atomic
def book(user, q, warehouse, qtys, valid_until):
    """Ganti seluruh booking penawaran ini dengan qtys {product_id: qty} di gudang terpilih."""
    from inventory.models import Product
    if q.sale_id:
        raise BusinessError("Penawaran sudah jadi penjualan — booking ikut pesanannya.")
    if valid_until < timezone.localdate():
        raise BusinessError("Tanggal berlaku booking sudah lewat.")
    # kunci baris stok agar dua sales tidak membooking stok yang sama bersamaan
    list(StockLevel.objects.select_for_update().filter(warehouse=warehouse, product_id__in=list(qtys)))
    release_quotation(q, user, "Diganti booking baru", log=False)
    rows = {r["product"].pk: r for r in plan(q, warehouse)}
    made = {}
    for pid, qty in qtys.items():
        qty = round_qty(qty or 0)
        if qty <= 0:
            continue
        r = rows.get(pid)
        if r is None:
            continue
        if qty > r["qty"]:
            raise BusinessError(f"Booking {r['product'].sku} melebihi qty penawaran ({r['qty'].normalize()}).")
        if qty > r["available"]:
            raise BusinessError(f"Stok tersedia {r['product'].sku} di {warehouse.name} hanya "
                                f"{r['available'].normalize()} (sisanya sudah dibooking).")
        StockBooking.objects.create(product=Product(pk=pid), warehouse=warehouse, qty=qty, quotation=q,
                                    customer_name=q.customer_name[:200], valid_until=valid_until, created_by=user)
        made[r["product"].sku] = qty
    audit.log(user, "penawaran.booking", q, data={"gudang": warehouse.code, "barang": made, "s_d": valid_until})
    return made


def release_quotation(q, user=None, reason="Dilepas", log=True):
    n = (StockBooking.objects.filter(quotation=q, released_at__isnull=True)
         .update(released_at=timezone.now(), release_reason=reason[:200]))
    if n and log and user is not None:
        audit.log(user, "penawaran.booking_lepas", q, reason=reason)
    return n


def attach_sale(q, sale):
    """Penawaran jadi penjualan → booking ikut pesanan (tidak kedaluwarsa sampai barang dikirim)."""
    StockBooking.objects.filter(quotation=q, released_at__isnull=True).update(sale=sale)


def release_sale(sale, reason):
    StockBooking.objects.filter(sale=sale, released_at__isnull=True).update(released_at=timezone.now(),
                                                                           release_reason=reason[:200])


def consume(sale, product, qty):
    """Barang dikirim lewat surat jalan → booking pesanan untuk barang itu berkurang sebanyak qty kirim."""
    left = round_qty(qty)
    for b in StockBooking.objects.select_for_update().filter(sale=sale, product=product, released_at__isnull=True):
        if left <= 0:
            break
        if b.qty <= left:
            left -= b.qty
            b.released_at, b.release_reason = timezone.now(), "Dikirim (surat jalan)"
            b.save(update_fields=["released_at", "release_reason"])
        else:
            b.qty -= left
            b.save(update_fields=["qty"])
            left = ZERO


# ------------------------------------------------------------------ booking manual (menu stok)

def can_book(user, warehouse):
    """Sales/Gudang/Admin/Finance (stock.view) untuk gudang cabangnya; Owner/Admin/Super finance semua gudang."""
    from core.branchscope import sales_locked
    from core.permissions import can
    if not can(user, "stock.view"):
        return False
    return not sales_locked(user) or bool(user.branch_id and user.branch_id == warehouse.branch_id)


EXPIRY_WARN_DAYS = 2      # v1.10.41: pengingat mulai H-2 sebelum "berlaku s/d"


def expiring(user, today=None):
    """Booking (belum jadi penjualan) yang habis dalam EXPIRY_WARN_DAYS hari, untuk lonceng user ini: booking buatannya
    sendiri, booking gudang cabangnya (Gudang), atau semua (Owner/Admin)."""
    from core.permissions import ADMIN, GUDANG, OWNER, user_roles
    roles = user_roles(user)
    if not roles:
        return []
    today = today or timezone.localdate()
    qs = (StockBooking.objects.filter(released_at__isnull=True, sale__isnull=True,
                                      valid_until__range=(today, today + timedelta(days=EXPIRY_WARN_DAYS)))
          .select_related("product", "warehouse", "quotation").order_by("valid_until", "id"))
    if not roles & {OWNER, ADMIN}:
        mine = Q(created_by=user)
        if GUDANG in roles and user.branch_id:
            mine |= Q(warehouse__branch_id=user.branch_id)
        qs = qs.filter(mine)
    return list(qs)


def available(product, warehouse):
    level = StockLevel.objects.filter(product=product, warehouse=warehouse).first()
    stock = level.qty if level else ZERO
    return stock - booked_map([product], [warehouse]).get((product.pk, warehouse.pk), ZERO)


@transaction.atomic
def book_manual(user, product, warehouse, qty, for_whom, valid_until, receipt_line=None):
    """Booking manual (tanpa penawaran) — stok fisik tetap, stok tersedia berkurang."""
    from django.core.exceptions import PermissionDenied
    if not can_book(user, warehouse):
        raise PermissionDenied("Anda hanya bisa membooking stok gudang cabang Anda sendiri.")
    if not product.track_stock:
        raise BusinessError("Barang non-stok tidak bisa dibooking.")
    for_whom = " ".join((for_whom or "").split())[:200]
    if not for_whom:
        raise BusinessError("Isi untuk siapa booking ini.")
    qty = round_qty(qty or 0)
    if qty <= 0:
        raise BusinessError("Qty booking harus lebih dari 0.")
    if valid_until is None or valid_until < timezone.localdate():
        raise BusinessError("Isi tanggal berlaku (hari ini atau sesudahnya).")
    list(StockLevel.objects.select_for_update().filter(product=product, warehouse=warehouse))
    avail = available(product, warehouse)
    if qty > avail:
        raise BusinessError(f"Stok tersedia {product.sku} di {warehouse.name} hanya {max(avail, ZERO).normalize()} "
                            "(sisanya sudah dibooking).")
    b = StockBooking.objects.create(product=product, warehouse=warehouse, qty=qty, customer_name=for_whom,
                                    valid_until=valid_until, created_by=user, receipt_line=receipt_line)
    audit.log(user, "stok.booking", b, data={"sku": product.sku, "gudang": warehouse.code, "qty": qty,
                                             "untuk": for_whom, "s_d": valid_until})
    return b


@transaction.atomic
def release_one(user, booking_id, reason="Dilepas manual"):
    from django.core.exceptions import PermissionDenied
    b = StockBooking.objects.select_for_update().select_related("warehouse", "product").get(pk=booking_id)
    if b.released_at:
        return b
    if not can_book(user, b.warehouse):
        raise PermissionDenied("Booking ini milik gudang cabang lain.")
    b.released_at, b.release_reason = timezone.now(), reason[:200]
    b.save(update_fields=["released_at", "release_reason"])
    audit.log(user, "stok.booking_lepas", b, data={"sku": b.product.sku, "qty": b.qty, "untuk": b.customer_name},
              reason=reason)
    return b
