from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core import audit
from core.exceptions import BusinessError
from core.models import DocumentSequence  # noqa: F401 (dipakai excel.py)
from core.money import round_qty
from inventory.models import Product, StockMovement
from inventory.services import apply_movement

from .models import PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine

ZERO = Decimal("0")


def default_warehouse(user=None):
    """Gudang penerima bawaan: gudang aktif cabang pengguna, kalau tidak ada gudang aktif pertama."""
    from core.models import Warehouse
    qs = Warehouse.objects.filter(is_active=True).order_by("id")
    branch_id = getattr(user, "branch_id", None)
    return (qs.filter(branch_id=branch_id).first() if branch_id else None) or qs.first()


def find_product(type_code, create=False, user=None):
    """Cari barang di katalog (tanpa beda huruf besar/kecil).
    create=True: buat bila belum ada (nama dari price list)."""
    code = (type_code or "").strip()
    if not code:
        return None
    p = Product.objects.filter(sku__iexact=code).first()
    if p or not create:
        return p
    from pricing import services as pricing
    pl = pricing.get(code)
    p = Product.objects.create(sku=code[:60], name=((pl.description if pl else "") or code)[:500],
                               unit="pcs")
    audit.log(user, "barang.baru_dari_barang_masuk", p, data={"sku": p.sku})
    return p


def refresh_received(po_line_ids):
    for pl in PurchaseOrderLine.objects.select_for_update().filter(pk__in=set(po_line_ids)):
        total = (ReceiptLine.objects.filter(po_line=pl, receipt__is_void=False).aggregate(s=Sum("qty"))["s"] or ZERO)
        if pl.qty_received != total:
            pl.qty_received = total
            pl.save(update_fields=["qty_received"])


def match_po_line(type_code, supplier=""):
    """Baris order tertua yang masih menunggu untuk tipe ini (supplier sama bila diisi)."""
    qs = PurchaseOrderLine.objects.filter(type_code__iexact=(type_code or "").strip(), is_cancelled=False)
    if supplier:
        qs = qs.filter(po__supplier__iexact=supplier)
    for pl in qs.select_related("po").order_by("po__order_date", "po_id", "line_no", "id"):
        if pl.outstanding > 0:
            return pl
    return None


@transaction.atomic
def create_po(user, header, lines, source=PurchaseOrder.MANUAL, source_key=None):
    if not lines:
        raise BusinessError("Minimal satu barang harus diisi.")
    date = header.get("order_date") or timezone.localdate()
    po = PurchaseOrder.objects.create(
        number=DocumentSequence.next_number("PO", date), supplier=(header.get("supplier") or "").strip()[:60],
        reference=(header.get("reference") or "").strip()[:100], title=(header.get("title") or "").strip()[:200],
        notes=header.get("notes") or "", order_date=header.get("order_date"), source=source,
        source_key=source_key, created_by=user)
    for i, l in enumerate(lines, start=1):
        add_po_line(po, l, i)
    audit.log(user, "order.buat", po, data={"baris": len(lines), "supplier": po.supplier})
    return po


def add_po_line(po, l, line_no=None):
    qty = round_qty(l["qty"])
    if qty <= 0:
        raise BusinessError(f"Qty order {l['type_code']} harus lebih dari 0.")
    code = l["type_code"].strip()[:60]
    return PurchaseOrderLine.objects.create(
        po=po, line_no=l.get("line_no") or line_no or 0, type_code=code,
        product=l.get("product") or find_product(code), qty_ordered=qty,
        booking=(l.get("booking") or "")[:255],
        notes=(l.get("notes") or "")[:255], is_cancelled=bool(l.get("is_cancelled")),
        cancel_reason=(l.get("cancel_reason") or "")[:255], source_key=l.get("source_key"))


@transaction.atomic
def cancel_po_line(line_id, user, reason):
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise BusinessError("Alasan pembatalan wajib diisi.")
    pl = PurchaseOrderLine.objects.select_for_update().get(pk=line_id)
    if pl.is_cancelled:
        return pl
    pl.is_cancelled = True
    pl.cancel_reason = reason[:255]
    pl.save(update_fields=["is_cancelled", "cancel_reason"])
    audit.log(user, "order.baris_batal", pl.po, data={"tipe": pl.type_code, "qty": pl.qty_ordered}, reason=reason)
    return pl


def _receipt_line(receipt, l, user):
    qty = round_qty(l["qty"])
    if qty <= 0:
        raise BusinessError(f"Qty {l['type_code']} harus lebih dari 0.")
    affects = bool(l.get("affects_stock", True))
    product = l.get("product") or find_product(l["type_code"], create=affects, user=user)
    po_line = l.get("po_line")
    if po_line is None and l.get("auto_match", True):
        po_line = (match_po_line(l["type_code"], l.get("supplier") or receipt.supplier)
                   or match_po_line(l["type_code"], ""))
    rl = ReceiptLine.objects.create(
        receipt=receipt, po_line=po_line, product=product, type_code=l["type_code"].strip()[:60],
        warehouse=l["warehouse"], qty=qty, affects_stock=affects, booking=(l.get("booking") or "")[:255],
        notes=(l.get("notes") or "")[:255], source_key=l.get("source_key"))
    if affects:
        apply_movement(product, rl.warehouse, qty, StockMovement.RECEIPT, user,
                       reference=f"{receipt.number} {receipt.supplier_doc}".strip()[:100],
                       reason=f"Barang masuk {receipt.supplier}".strip() + (f" · booking: {rl.booking}" if rl.booking else ""),
                       receipt_line=rl)
    _book_from_receipt(rl, l, user)
    return rl


def _book_from_receipt(rl, l, user):
    """v1.10.78: booking customer dari form Barang masuk — qty yang baru datang dicadangkan (stok fisik tetap)."""
    books = l.get("bookings") or []
    if not books:
        return
    if not rl.affects_stock:
        raise BusinessError(f"{rl.type_code}: booking hanya untuk barang yang menambah stok.")
    if sum(q for _, q in books) > rl.qty:
        raise BusinessError(f"Total booking {rl.type_code} di {rl.warehouse.name} melebihi qty masuk.")
    from django.core.exceptions import PermissionDenied
    from inventory.booking import book_manual
    for name, qty in books:
        try:
            book_manual(user, rl.product, rl.warehouse, qty, name, l.get("booking_until"), receipt_line=rl)
        except PermissionDenied as e:
            raise BusinessError(f"{rl.type_code}: {e}")


@transaction.atomic
def create_receipt(user, header, lines, source=Receipt.MANUAL, source_key=None):
    if not lines:
        raise BusinessError("Minimal satu barang harus diisi.")
    date = header["date"]
    if source == Receipt.MANUAL and date > timezone.localdate():
        raise BusinessError("Tanggal datang tidak boleh di masa depan.")
    r = Receipt.objects.create(
        number=DocumentSequence.next_number("BM", date), date=date, supplier=(header.get("supplier") or "").strip()[:60],
        supplier_doc=(header.get("supplier_doc") or "").strip()[:100], notes=header.get("notes") or "",
        source=source, source_key=source_key, created_by=user)
    rls = [_receipt_line(r, l, user) for l in lines]
    refresh_received([rl.po_line_id for rl in rls if rl.po_line_id])
    audit.log(user, "barang_masuk.buat", r, data={"baris": len(rls), "sj": r.supplier_doc,
                                                  "tambah_stok": sum(1 for x in rls if x.affects_stock)})
    return r


def is_arrival_key(key):
    """Kunci impor milik unggahan "khusus barang datang": `DTG|…`."""
    return (key or "").split("|", 1)[0] == "DTG"


@transaction.atomic
def void_receipt(receipt_id, user, reason):
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise BusinessError("Alasan pembatalan wajib diisi (minimal 5 karakter).")
    r = Receipt.objects.select_for_update().get(pk=receipt_id)
    if r.is_void:
        return r
    for rl in r.lines.select_related("product", "warehouse"):
        moved = rl.stock_movements.filter(movement_type=StockMovement.RECEIPT).exists()
        undone = rl.stock_movements.filter(movement_type=StockMovement.RECEIPT_VOID).exists()
        if moved and not undone:
            apply_movement(rl.product, rl.warehouse, -rl.qty, StockMovement.RECEIPT_VOID, user,
                           reference=r.number, reason=f"Batal barang masuk: {reason}", receipt_line=rl)
    from inventory.models import StockBooking
    StockBooking.objects.filter(receipt_line__receipt=r, released_at__isnull=True).update(
        released_at=timezone.now(), release_reason="Barang masuk dibatalkan")
    r.is_void = True
    r.void_reason = reason
    r.voided_by = user
    r.voided_at = timezone.now()
    if is_arrival_key(r.source_key):
        # v1.10.110: unggahan "khusus barang datang" yang dibatalkan melepas tanda sudah-diunggah, supaya file yang
        # sama bisa diunggah ulang (mis. salah tanggal batas → semuanya jadi riwayat). Unggahan DEL ORDER lengkap
        # sengaja tetap menyimpan tandanya: file itu diunggah berulang dan BM yang dibatalkan tidak boleh hidup lagi.
        r.lines.update(source_key=None)
        r.source_key = None
    r.save()
    refresh_received([rl.po_line_id for rl in r.lines.all() if rl.po_line_id])
    audit.log(user, "barang_masuk.batal", r, reason=reason)
    return r
