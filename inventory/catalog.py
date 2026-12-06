"""Cari barang dari SKU (tanpa beda huruf besar/kecil)."""
from core import audit

from .models import Product


def find(sku, active_only=False):
    """Barang dengan SKU ini, atau None."""
    sku = (sku or "").strip()
    if not sku:
        return None
    qs = Product.objects.filter(sku__iexact=sku)
    if active_only:
        qs = qs.filter(is_active=True)
    return qs.first()


def pick(sku):
    """Barang dari SKU untuk form penjualan/penawaran: yang aktif dulu."""
    sku = (sku or "").strip()
    if not sku:
        return None
    return Product.objects.filter(sku__iexact=sku).order_by("-is_active").first()


def resolve(product, user=None):
    """Barang untuk dicatat: barang baru (belum disimpan, mis. dari price list / non-stok) → pakai yang SKU-nya sudah
    ada, atau disimpan sebagai barang baru."""
    if product.pk is not None:
        return product
    existing = find(product.sku)
    if existing is not None:
        return existing
    product.save()
    audit.log(user, "barang.baru_dari_pricelist" if product.track_stock else "barang.non_stok", product,
              data={"sku": product.sku})
    return product
