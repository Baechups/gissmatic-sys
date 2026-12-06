from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from core.models import Warehouse


class Category(models.Model):
    name = models.CharField("Nama kategori", max_length=100)

    class Meta:
        ordering = ["name"]
        verbose_name = "Kategori"
        constraints = [models.UniqueConstraint(fields=["name"], name="uniq_category_name")]

    def __str__(self):
        return self.name


class Product(models.Model):
    sku = models.CharField("SKU / kode", max_length=60)
    name = models.CharField("Nama barang / deskripsi", max_length=500)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, verbose_name="Kategori")
    unit = models.CharField("Satuan", max_length=20, default="pcs")
    # False = barang non-stok (diketik bebas di penjualan / jasa): tidak tampil di Barang & Stok,
    # surat jalan tidak mengurangi stok
    track_stock = models.BooleanField("Barang stok", default=True, db_index=True)
    min_stock = models.DecimalField(
        "Batas minimum stok (per gudang)", max_digits=14, decimal_places=2, default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    sell_price = models.DecimalField(
        "Harga jual", max_digits=18, decimal_places=2, default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    description = models.TextField("Keterangan", blank=True)
    # v1.10.13: kondisi barang untuk tim penjualan (segel buka, bekas demo, dus penyok…) — tampil di form penjualan
    stock_note = models.CharField("Catatan gudang", max_length=200, blank=True)
    is_active = models.BooleanField("Aktif", default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sku"]
        verbose_name = "Barang"
        constraints = [models.UniqueConstraint(fields=["sku"], name="uniq_product_sku")]

    def __str__(self):
        return f"{self.sku} · {self.name}"


class StockLevel(models.Model):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="levels")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="levels")
    qty = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    # Lokasi rak: teks bebas seperti label di rak (mis. "B3"), diisi di detail barang
    location = models.CharField("Lokasi rak", max_length=20, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["product", "warehouse"], name="uniq_stocklevel_product_wh"),
        ]

    @property
    def is_low(self):
        return self.product.min_stock > 0 and self.qty <= self.product.min_stock

    @property
    def shortage(self):
        return max(self.product.min_stock - self.qty, Decimal("0"))


class StockMovement(models.Model):
    OPENING, IN, OUT, ADJUST = "opening", "in", "out", "adjust"
    TRANSFER_OUT, TRANSFER_IN = "transfer_out", "transfer_in"
    SALE, SALE_CANCEL = "sale", "sale_cancel"
    RECEIPT, RECEIPT_VOID = "receipt", "receipt_void"
    DELIVERY, DELIVERY_VOID = "delivery", "delivery_void"
    DELIVERY_EDIT = "delivery_edit"
    RETURN, RETURN_VOID = "return", "return_void"
    OUT_VOID = "out_void"                                                               # v1.10.52: batal Barang Keluar
    TYPE_CHOICES = [
        (OPENING, "Stok awal"),
        (IN, "Stok masuk"),
        (OUT, "Stok keluar"),
        (ADJUST, "Penyesuaian opname"),
        (TRANSFER_OUT, "Transfer keluar"),
        (TRANSFER_IN, "Transfer masuk"),
        (SALE, "Penjualan"),
        (SALE_CANCEL, "Pembatalan penjualan"),
        (RECEIPT, "Barang masuk (order)"),
        (RECEIPT_VOID, "Batal barang masuk"),
        (DELIVERY, "Surat jalan"),
        (DELIVERY_VOID, "Batal surat jalan"),
        (DELIVERY_EDIT, "Ubah surat jalan"),
        (RETURN, "Retur penjualan"),
        (RETURN_VOID, "Batal retur"),
        (OUT_VOID, "Batal barang keluar"),
    ]

    created_at = models.DateTimeField("Waktu", auto_now_add=True, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="movements", verbose_name="Barang")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="movements", verbose_name="Gudang")
    movement_type = models.CharField("Jenis", max_length=20, choices=TYPE_CHOICES, db_index=True)
    qty_change = models.DecimalField("Perubahan", max_digits=14, decimal_places=2)
    balance_after = models.DecimalField("Saldo setelah", max_digits=14, decimal_places=2)
    reference = models.CharField("Referensi", max_length=100, blank=True)
    reason = models.TextField("Alasan / keterangan", blank=True)
    sale_line = models.ForeignKey("sales.SaleLine", null=True, blank=True, on_delete=models.PROTECT, related_name="stock_movements")
    transfer_group = models.UUIDField(null=True, blank=True)
    receipt_line = models.ForeignKey("purchasing.ReceiptLine", null=True, blank=True, on_delete=models.PROTECT, related_name="stock_movements")
    delivery_line = models.ForeignKey("delivery.DeliveryLine", null=True, blank=True, on_delete=models.PROTECT, related_name="stock_movements")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="Dicatat oleh")

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Pergerakan stok"
        constraints = [
            # Satu baris penjualan hanya bisa mengurangi stok sekali dan membalik sekali.
            models.UniqueConstraint(
                fields=["sale_line", "movement_type"], condition=Q(sale_line__isnull=False),
                name="uniq_movement_per_sale_line_type",
            ),
            models.UniqueConstraint(fields=["receipt_line", "movement_type"], condition=Q(receipt_line__isnull=False),
                                    name="uniq_movement_per_receipt_line_type"),
            models.UniqueConstraint(fields=["delivery_line", "movement_type"], condition=Q(delivery_line__isnull=False),
                                    name="uniq_movement_per_delivery_line_type"),
        ]

    def __str__(self):
        return f"{self.get_movement_type_display()} {self.product.sku} {self.qty_change}"


class StockBooking(models.Model):
    """Booking stok dari penawaran: mencadangkan qty di satu gudang untuk pelanggan tertentu.
    Tidak mengubah stok fisik — hanya mengurangi stok *tersedia* yang dilihat sales lain.
    Aktif selama belum dilepas dan (sudah jadi penjualan, atau belum lewat berlaku s/d)."""
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="bookings")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="bookings")
    qty = models.DecimalField("Qty booking", max_digits=14, decimal_places=2)
    quotation = models.ForeignKey("quotations.Quotation", null=True, blank=True, on_delete=models.CASCADE,
                                  related_name="bookings")
    sale = models.ForeignKey("sales.Sale", null=True, blank=True, on_delete=models.SET_NULL, related_name="bookings")
    customer_name = models.CharField(max_length=200, blank=True)
    # v1.10.78: booking langsung dari form Barang masuk (qty yang baru datang dicadangkan untuk customer)
    receipt_line = models.ForeignKey("purchasing.ReceiptLine", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="bookings")
    valid_until = models.DateField("Berlaku s/d")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True, db_index=True)
    release_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Booking stok"
        constraints = [models.CheckConstraint(condition=Q(qty__gt=0), name="booking_qty_positive")]


class StockIssue(models.Model):
    """Barang Keluar manual (v1.10.52): barang keluar tanpa penjualan — dipakai sendiri, rusak, sampel, hilang.
    Tiap baris mengurangi stok lewat pergerakan OUT (referensi = nomor dokumen); batal → OUT_VOID (stok kembali)."""
    OWN_USE, DAMAGED, SAMPLE, LOST, OTHER = "own_use", "damaged", "sample", "lost", "other"
    REASON_CHOICES = [(OWN_USE, "Dipakai sendiri"), (DAMAGED, "Rusak"), (SAMPLE, "Sampel / demo"), (LOST, "Hilang"),
                      (OTHER, "Lainnya")]

    number = models.CharField("Nomor", max_length=30, unique=True)
    date = models.DateField("Tanggal", db_index=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="+", verbose_name="Gudang")
    reason = models.CharField("Alasan", max_length=20, choices=REASON_CHOICES)
    notes = models.TextField("Keterangan", blank=True)
    source_key = models.CharField(max_length=255, null=True, blank=True, unique=True)
    is_void = models.BooleanField(default=False)
    void_reason = models.TextField(blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Barang keluar"

    def __str__(self):
        return self.number

    @property
    def reason_text(self):
        """Alasan + keterangan, untuk kolom alasan pergerakan stok."""
        return " · ".join(x for x in (self.get_reason_display(), " ".join(self.notes.split())) if x)


class StockIssueLine(models.Model):
    issue = models.ForeignKey(StockIssue, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveIntegerField(default=0)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+", verbose_name="Barang")
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])

    class Meta:
        ordering = ["position", "id"]
