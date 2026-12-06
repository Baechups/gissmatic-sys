"""Hapus barang (SKU) — hanya barang yang stoknya 0 di semua gudang dan belum pernah dipakai transaksi (v1.10.15).

Semua relasi ke Product memakai on_delete=PROTECT; barang yang sudah dipakai cukup dinonaktifkan (Ubah data)
supaya riwayatnya tetap utuh."""
from django.db import transaction
from django.db.models.deletion import ProtectedError

from core import audit

from .models import Product, StockLevel

# label alasan di pesan / tooltip; relasi baru yang belum ada di sini memakai verbose_name modelnya
LABELS = {
    "StockMovement": "riwayat stok", "StockBooking": "booking", "SaleLine": "penjualan",
    "QuotationLine": "penawaran", "PurchaseOrderLine": "order list", "ReceiptLine": "barang masuk",
    "DeliveryLine": "surat jalan", "SerialNumber": "serial number", "SupplierPOLine": "PO supplier",
    "Claim": "klaim garansi",
    "StockIssueLine": "barang keluar",
}


def _relations():
    """Semua relasi balik ke Product (termasuk related_name="+") selain StockLevel."""
    for f in Product._meta.get_fields(include_hidden=True):
        if f.one_to_many and f.auto_created and f.related_model is not StockLevel:
            yield f


def blockers(products):
    """{product_id: [alasan, …]} — daftar kosong = barang boleh dihapus."""
    ids = [p.pk for p in products]
    out = {pk: [] for pk in ids}
    if not ids:
        return out
    for pk in (StockLevel.objects.filter(product_id__in=ids).exclude(qty=0).order_by()
               .values_list("product_id", flat=True).distinct()):
        out[pk].append("masih ada stok")
    for f in _relations():
        label = LABELS.get(f.related_model.__name__, str(f.related_model._meta.verbose_name))
        col = f.field.attname
        for pk in f.related_model.objects.filter(**{f"{col}__in": ids}).order_by().values_list(col, flat=True).distinct():
            if label not in out[pk]:
                out[pk].append(label)
    return out


def delete_products(ids, user):
    """Hapus barang yang boleh dihapus. Kembali (terhapus [sku], dilewati [(sku, alasan)])."""
    deleted, skipped = [], []
    with transaction.atomic():
        products = list(Product.objects.select_for_update(of=("self",)).select_related("category")
                        .filter(pk__in=ids).order_by("sku"))
        why = blockers(products)
        for p in products:
            if why[p.pk]:
                skipped.append((p.sku, ", ".join(why[p.pk])))
                continue
            try:
                with transaction.atomic():
                    audit.log(user, "barang.hapus", p, data={"sku": p.sku, "nama": p.name,
                                                             "kategori": p.category.name if p.category else ""})
                    StockLevel.objects.filter(product=p).delete()
                    p.delete()
            except ProtectedError:      # baru saja dipakai transaksi lain
                skipped.append((p.sku, "baru dipakai transaksi"))
                continue
            deleted.append(p.sku)
    return deleted, skipped
