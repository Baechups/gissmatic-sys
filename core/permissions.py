"""Pemeriksaan hak akses berbasis peran — selalu dijalankan di server."""
from functools import wraps

from django.core.exceptions import PermissionDenied

OWNER = "owner"
ADMIN = "admin"
SALES = "sales"
GUDANG = "gudang"
KARYAWAN = "karyawan"
FINANCE = "finance"

ROLE_CHOICES = [
    (OWNER, "Owner"),
    (ADMIN, "Admin"),
    (SALES, "Sales"),
    (GUDANG, "Gudang"),
    (KARYAWAN, "Karyawan"),
    (FINANCE, "Finance"),
]
ROLE_LABELS = dict(ROLE_CHOICES)

# Kemampuan → peran yang diizinkan. Owner selalu diizinkan.
CAPABILITIES = {
    "settings.company": set(),             # hanya Owner
    "users.manage": {ADMIN},
    "audit.view": {ADMIN},
    "customers.manage": {ADMIN, FINANCE, SALES},
    "sales.manage": {ADMIN, FINANCE, SALES},        # draft, konfirmasi, pembayaran, invoice
    "sales.view": {ADMIN, FINANCE, SALES, GUDANG},  # lihat menu penjualan (daftar, detail, unduh) — Gudang: lihat saja
    "invoice.create": {ADMIN, FINANCE, SALES, GUDANG},  # buat invoice dari penjualan terkonfirmasi (Gudang juga)
    "payments.add": {ADMIN, FINANCE, SALES, GUDANG},    # catat pembayaran pelanggan (Gudang juga; batal = payments.void)
    "sales.cancel": {ADMIN, FINANCE, SALES},        # batalkan penjualan terkonfirmasi (Sales: cabangnya, v1.10.13)
    "quotations.delete_any": {ADMIN, FINANCE},      # hapus penawaran milik siapa pun (Sales: hanya miliknya)               # batalkan penjualan terkonfirmasi
    "payments.void": {ADMIN, FINANCE},
    "reports.sales": {ADMIN, FINANCE, SALES},
    "stock.view": {ADMIN, FINANCE, SALES, GUDANG},
    "stock.manage": {ADMIN, FINANCE, GUDANG},       # barang & pergerakan stok
    "stock.delete": {ADMIN, FINANCE, GUDANG, SALES},  # hapus SKU tanpa stok & riwayat (v1.10.15)
    "docs.stamp": {ADMIN, FINANCE, SALES},
    "pricelist.view": {ADMIN, FINANCE, SALES},      # lihat harga P1 & hitung harga jual
    "pricelist.manage": {ADMIN, FINANCE},           # unggah/ubah price list
    "purchase.view": {ADMIN, FINANCE, SALES, GUDANG},   # order list ke principal
    "purchase.manage": {ADMIN, FINANCE, GUDANG},        # input order & barang masuk
    "delivery.manage": {ADMIN, FINANCE, SALES, GUDANG}, # surat jalan & serial number
    "finance.manage": {ADMIN, FINANCE},       # menu Finance: kas, tagihan, hutang supplier
    "supplier_po.view": {ADMIN, FINANCE, SALES, GUDANG},  # menu Pembelian: lihat PO supplier & catatan internal (v1.10.35)
    "supplier_po.manage": {ADMIN, FINANCE, SALES, GUDANG},  # buat/ubah PO supplier — semua cabang (v1.10.39)
    "supplier_po.approve": {ADMIN, FINANCE},        # setujui PO supplier → PDF bisa diunduh (Owner juga); Sales/Gudang tidak
    "returns.manage": {ADMIN, FINANCE, SALES, GUDANG},  # retur barang & nota kredit (v1.9.94)
    "returns.cancel": {ADMIN, FINANCE},                 # batalkan nota kredit
    "tax.export": {ADMIN, FINANCE},                     # export e-Faktur Coretax (v1.9.95)
    "reports.profit": set(),                            # laba kotor & komisi sales — hanya Owner (v1.9.96)
}


def user_roles(user):
    if not user or not user.is_authenticated or not user.is_active:
        return set()
    cached = getattr(user, "_role_cache", None)
    if cached is None:
        cached = set(user.groups.values_list("name", flat=True))
        if user.is_superuser:
            cached.add(OWNER)
        user._role_cache = cached
    return cached


def has_role(user, *roles):
    r = user_roles(user)
    return OWNER in r or bool(r.intersection(roles))


def can_delete_sales_docs(user):
    """Hapus penjualan (draft) & invoice: hanya Owner, Admin, Finance, atau user bertanda 'Super sales'."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    return has_role(user, ADMIN, FINANCE) or bool(getattr(user, "super_sales", False))


def can_delete_sales(user):
    """Hapus penjualan (draft & yang sudah dibatalkan): Owner, Admin, Finance, Sales (v1.10.13), atau Super sales.
    Cabang dibatasi di view (sales_scope / check_sale_branch). Hapus invoice tetap can_delete_sales_docs."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    return has_role(user, ADMIN, FINANCE, SALES) or bool(getattr(user, "super_sales", False))


def require_delete_sales(user):
    if not can_delete_sales(user):
        raise PermissionDenied("Anda tidak punya hak menghapus penjualan.")


def require_delete_sales_docs(user):
    if not can_delete_sales_docs(user):
        raise PermissionDenied("Hanya Owner, Admin, atau Super sales yang bisa menghapus penjualan/invoice.")


def can(user, capability):
    if capability not in CAPABILITIES:
        raise KeyError(f"Kemampuan tidak dikenal: {capability}")
    r = user_roles(user)
    if OWNER in r:
        return True
    return bool(r.intersection(CAPABILITIES[capability]))


def require(user, capability):
    if not can(user, capability):
        raise PermissionDenied("Anda tidak memiliki izin untuk tindakan ini.")


def capability_required(capability):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            require(request.user, capability)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator
