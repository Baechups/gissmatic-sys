"""Barang Keluar (v1.10.52): daftar semua stok yang keluar gudang + Barang Keluar manual (StockIssue).

Daftar diambil dari StockMovement: jenis keluar (qty < 0) dihitung keluar, pembatalannya (qty > 0) jadi pengurang supaya
total bersih benar. Penyesuaian opname & update stok tidak ikut — itu koreksi, bukan barang keluar."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.models import DocumentSequence
from core.money import round_qty

from .models import StockIssue, StockIssueLine, StockLevel, StockMovement
from .services import apply_movement

ZERO = Decimal("0")
M = StockMovement

# jenis di filter daftar: kunci → (label, jenis pergerakan)
KINDS = {
    "delivery": ("Surat jalan", [M.DELIVERY, M.DELIVERY_EDIT]),
    "sale": ("Penjualan (ready)", [M.SALE]),
    "transfer": ("Transfer keluar", [M.TRANSFER_OUT]),
    "manual": ("Keluar manual", [M.OUT]),
    "void": ("Pembatalan", [M.SALE_CANCEL, M.DELIVERY_VOID, M.OUT_VOID]),
}
OUT_TYPES = [t for k, (_, ts) in KINDS.items() if k != "void" for t in ts]
VOID_TYPES = KINDS["void"][1]
BADGE = {M.DELIVERY: "b-info", M.DELIVERY_EDIT: "b-info", M.SALE: "b-ok", M.TRANSFER_OUT: "b-grey",
         M.OUT: "b-warn"}


def outgoing():
    """Pergerakan keluar gudang + pembatalannya (pengurang)."""
    return (M.objects
            .filter(Q(movement_type__in=OUT_TYPES, qty_change__lt=0) | Q(movement_type__in=VOID_TYPES, qty_change__gt=0)
                    | Q(movement_type=M.DELIVERY_EDIT, qty_change__gt=0))
            .select_related("product", "warehouse", "created_by"))


def free_stock(product, warehouse):
    """Stok bebas = stok gudang − jatah pesanan indent yang stoknya belum dipotong (v1.10.40)."""
    from delivery.indent import indent_demand
    level = StockLevel.objects.filter(product=product, warehouse=warehouse).values_list("qty", flat=True).first() or ZERO
    return level - indent_demand([product.pk], [warehouse.pk]).get((product.pk, warehouse.pk), ZERO)


@transaction.atomic
def create_issue(user, header, lines, source_key=None):
    """header: date, warehouse, reason, notes. lines: [{product, qty}] → StockIssue. Idempoten lewat source_key."""
    if source_key:
        existing = StockIssue.objects.filter(source_key=source_key).first()
        if existing:
            return existing
    wh = header["warehouse"]
    if header.get("reason") not in dict(StockIssue.REASON_CHOICES):
        raise BusinessError("Pilih alasan barang keluar.")
    if header["reason"] == StockIssue.OTHER and not (header.get("notes") or "").strip():
        raise BusinessError("Alasan 'Lainnya' wajib diberi keterangan.")
    rows = [(l["product"], round_qty(l["qty"])) for l in lines if l.get("product")]
    if not rows:
        raise BusinessError("Isi minimal satu barang.")
    for i, (p, q) in enumerate(rows, 1):
        if q <= 0:
            raise BusinessError(f"Baris {i}: qty harus lebih dari 0.")
    need = {}
    for p, q in rows:
        need[p] = need.get(p, ZERO) + q
    for p in sorted(need, key=lambda x: x.pk):          # kunci stok urut id barang (cegah deadlock)
        StockLevel.objects.select_for_update().get_or_create(product=p, warehouse=wh)
        free = free_stock(p, wh)
        if need[p] > free:
            raise BusinessError(f"Stok bebas {p.sku} di {wh.name} hanya {free.normalize():f} {p.unit} "
                                f"(stok dikurangi jatah pesanan) — qty keluar {need[p].normalize():f}.")
    issue = StockIssue.objects.create(
        number=DocumentSequence.next_number("BK", header["date"]), date=header["date"], warehouse=wh,
        reason=header["reason"], notes=(header.get("notes") or "").strip(), source_key=source_key, created_by=user)
    for pos, (p, q) in enumerate(rows):
        StockIssueLine.objects.create(issue=issue, position=pos, product=p, qty=q)
        apply_movement(p, wh, -q, M.OUT, user, issue.number, issue.reason_text)
    audit.log(user, "stok.barang_keluar", issue, data={"nomor": issue.number, "gudang": wh.code,
                                                       "alasan": issue.get_reason_display(), "baris": len(rows)})
    return issue


@transaction.atomic
def void_issue(issue_id, user, reason):
    reason = (reason or "").strip()
    if not reason:
        raise BusinessError("Isi alasan pembatalan.")
    issue = StockIssue.objects.select_for_update().get(pk=issue_id)
    if issue.is_void:
        raise BusinessError("Barang keluar ini sudah dibatalkan.")
    for l in issue.lines.select_related("product").order_by("product_id", "id"):
        apply_movement(l.product, issue.warehouse, l.qty, M.OUT_VOID, user, issue.number,
                       f"Batal barang keluar — {reason}"[:255])
    issue.is_void, issue.void_reason, issue.voided_by, issue.voided_at = True, reason, user, timezone.now()
    issue.save(update_fields=["is_void", "void_reason", "voided_by", "voided_at"])
    audit.log(user, "stok.barang_keluar_batal", issue, data={"nomor": issue.number}, reason=reason)
    return issue
