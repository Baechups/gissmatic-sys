import uuid
from decimal import Decimal

from django.db import transaction

from core import audit
from core.exceptions import BusinessError
from core.models import Warehouse
from core.money import format_qty, round_qty

from .models import StockLevel, StockMovement

ZERO = Decimal("0")


def ensure_levels(product):
    """Baris stok 0 di setiap gudang."""
    for wh in Warehouse.objects.all():
        StockLevel.objects.get_or_create(product=product, warehouse=wh)


def _lock_level(product, warehouse):
    level, _ = StockLevel.objects.select_for_update().get_or_create(product=product, warehouse=warehouse)
    return level


def apply_movement(product, warehouse, qty_change, movement_type, user, reference="", reason="",
                   sale_line=None, transfer_group=None, receipt_line=None, delivery_line=None, allow_negative=False):
    """Satu-satunya jalan mengubah saldo stok. Harus dipanggil di dalam transaksi. Stok tidak boleh minus
    (v1.10.40: penjualan & surat jalan juga tidak lagi — barang indent baru mengurangi stok saat dikirim);
    allow_negative=True hanya untuk koreksi khusus."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("apply_movement harus dipanggil di dalam transaksi")
    qty_change = round_qty(qty_change)
    level = _lock_level(product, warehouse)
    new_qty = level.qty + qty_change
    if new_qty < 0 and qty_change < 0 and not allow_negative:
        raise BusinessError(
            f"Stok {product.sku} ({product.name}) di {warehouse.name} tidak cukup: "
            f"tersedia {format_qty(level.qty)} {product.unit}, dibutuhkan {format_qty(-qty_change)} {product.unit}."
        )
    level.qty = new_qty
    level.save(update_fields=["qty", "updated_at"])
    return StockMovement.objects.create(
        product=product, warehouse=warehouse, movement_type=movement_type,
        qty_change=qty_change, balance_after=new_qty, reference=reference or "",
        reason=reason or "", sale_line=sale_line, transfer_group=transfer_group, created_by=user,
        receipt_line=receipt_line, delivery_line=delivery_line,
    )


def _positive(qty):
    qty = round_qty(qty)
    if qty <= 0:
        raise BusinessError("Jumlah harus lebih dari 0.")
    return qty


def _require_reason(reason):
    if not (reason or "").strip():
        raise BusinessError("Alasan / keterangan wajib diisi.")


@transaction.atomic
def record_opening(product, warehouse, qty, user, reason=""):
    qty = round_qty(qty)
    if qty < 0:
        raise BusinessError("Stok awal tidak boleh negatif.")
    _lock_level(product, warehouse)
    if StockMovement.objects.filter(product=product, warehouse=warehouse).exists():
        raise BusinessError(
            "Barang ini sudah memiliki riwayat stok di gudang tersebut. Gunakan Stok Opname untuk menyesuaikan."
        )
    m = apply_movement(product, warehouse, qty, StockMovement.OPENING, user, reason=reason or "Stok awal")
    audit.log(user, "stok.awal", m, data={"sku": product.sku, "gudang": warehouse.code, "qty": qty})
    return m


@transaction.atomic
def stock_in(product, warehouse, qty, user, reference="", reason=""):
    _require_reason(reason or reference)
    m = apply_movement(product, warehouse, _positive(qty), StockMovement.IN, user, reference, reason)
    audit.log(user, "stok.masuk", m, data={"sku": product.sku, "gudang": warehouse.code, "qty": m.qty_change})
    return m


@transaction.atomic
def stock_out(product, warehouse, qty, user, reference="", reason=""):
    _require_reason(reason)
    m = apply_movement(product, warehouse, -_positive(qty), StockMovement.OUT, user, reference, reason)
    audit.log(user, "stok.keluar", m, data={"sku": product.sku, "gudang": warehouse.code, "qty": m.qty_change}, reason=reason)
    return m


@transaction.atomic
def adjust_to_count(product, warehouse, counted_qty, user, reason, reference=""):
    """Stok opname: catat selisih antara hasil hitung fisik dan saldo sistem."""
    _require_reason(reason)
    counted = round_qty(counted_qty)
    if counted < 0:
        raise BusinessError("Hasil hitung fisik tidak boleh negatif.")
    level = _lock_level(product, warehouse)
    before = level.qty
    diff = counted - before
    m = apply_movement(product, warehouse, diff, StockMovement.ADJUST, user, reference or "Stok opname", reason)
    audit.log(user, "stok.opname", m,
              data={"sku": product.sku, "gudang": warehouse.code, "sistem": before, "fisik": counted, "selisih": diff},
              reason=reason)
    return m


UPDATE_REF = "Update stok"


@transaction.atomic
def set_counts(user, changes, reason=""):
    """Update stok: ganti qty barang×gudang dengan angka baru (bukan menambah).
    changes: [(product, warehouse, qty_lama_di_layar, qty_baru)]. Selisih dicatat sebagai penyesuaian (ADJUST).
    Baris yang stoknya sudah berubah sejak halaman dibuka dilewati agar tidak menimpa transaksi lain.
    → (jumlah_diubah, [teks yang dilewati])"""
    reason = (reason or "").strip() or UPDATE_REF
    done, skipped, log = 0, [], []
    for product, warehouse, old, new in changes:
        new = round_qty(new)
        if new < 0:
            raise BusinessError(f"Stok {product.sku} di {warehouse.name} tidak boleh negatif.")
        level = _lock_level(product, warehouse)
        if old is not None and level.qty != round_qty(old):
            skipped.append(f"{product.sku} di {warehouse.name} (stok sudah berubah jadi {format_qty(level.qty)})")
            continue
        diff = new - level.qty
        if not diff:
            continue
        apply_movement(product, warehouse, diff, StockMovement.ADJUST, user, UPDATE_REF, reason)
        log.append({"sku": product.sku, "gudang": warehouse.code, "lama": level.qty, "baru": new, "selisih": diff})
        done += 1
    if log:
        audit.log(user, "stok.update", None, data={"barang": log}, reason=reason, object_type="stok")
    return done, skipped


@transaction.atomic
def transfer(product, from_wh, to_wh, qty, user, reason="", reference=""):
    if from_wh.pk == to_wh.pk:
        raise BusinessError("Gudang asal dan tujuan harus berbeda.")
    _require_reason(reason)
    qty = _positive(qty)
    # Kunci dalam urutan tetap untuk mencegah deadlock
    for wh in sorted([from_wh, to_wh], key=lambda w: w.pk):
        _lock_level(product, wh)
    group = uuid.uuid4()
    ref = reference or f"Transfer {from_wh.code}→{to_wh.code}"
    out_m = apply_movement(product, from_wh, -qty, StockMovement.TRANSFER_OUT, user, ref, reason, transfer_group=group)
    in_m = apply_movement(product, to_wh, qty, StockMovement.TRANSFER_IN, user, ref, reason, transfer_group=group)
    audit.log(user, "stok.transfer", out_m,
              data={"sku": product.sku, "dari": from_wh.code, "ke": to_wh.code, "qty": qty}, reason=reason)
    return out_m, in_m


def set_location(user, level, text):
    """Ganti lokasi rak satu baris stok (teks bebas, huruf besar); → True bila berubah. Dicatat di Audit Log."""
    loc = " ".join(str(text or "").upper().split())[:20]
    if loc == level.location:
        return False
    old = level.location
    level.location = loc
    level.save(update_fields=["location", "updated_at"])
    audit.log(user, "stok.lokasi_rak", level.product, {"gudang": level.warehouse.code, "lama": old, "baru": loc})
    return True


def stock_matrix(products, warehouses):
    """{product_id: {warehouse_id: qty}}"""
    levels = StockLevel.objects.filter(product__in=products, warehouse__in=warehouses)
    out = {}
    for lv in levels:
        out.setdefault(lv.product_id, {})[lv.warehouse_id] = lv.qty
    return out


def low_stock_levels():
    from django.db.models import F
    return (
        StockLevel.objects.select_related("product", "warehouse")
        .filter(product__is_active=True, product__min_stock__gt=0, qty__lte=F("product__min_stock"))
        .order_by("warehouse__code", "product__sku")
    )
