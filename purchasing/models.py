from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import Warehouse
from inventory.models import Product

ZERO = Decimal("0")


class PurchaseOrder(models.Model):
    """Order list dari pimpinan ke principal/supplier (hanya qty, tanpa harga)."""
    MANUAL, EXCEL = "manual", "excel"

    number = models.CharField("Nomor", max_length=30, unique=True)
    supplier = models.CharField("Supplier / jalur order", max_length=60, db_index=True,
                                help_text="Mis. ORDER, SPL")
    reference = models.CharField("No. PO / referensi", max_length=100, blank=True, db_index=True)
    title = models.CharField("Judul / keterangan order", max_length=200, blank=True)
    notes = models.TextField("Catatan", blank=True)
    order_date = models.DateField("Tanggal order", null=True, blank=True)
    source = models.CharField(max_length=10, default=MANUAL)
    source_key = models.CharField(max_length=255, null=True, blank=True, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-id"]
        verbose_name = "Order ke principal"

    def __str__(self):
        return f"{self.number} {self.title or self.reference}"

    @property
    def label(self):
        return self.title or self.reference or self.number


class PurchaseOrderLine(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    line_no = models.PositiveIntegerField("No.", default=0)
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.PROTECT, related_name="po_lines")
    type_code = models.CharField("Tipe", max_length=60, db_index=True)
    qty_ordered = models.DecimalField("Qty order", max_digits=14, decimal_places=2)
    qty_received = models.DecimalField("Qty datang", max_digits=14, decimal_places=2, default=ZERO)
    booking = models.CharField("Booking", max_length=255, blank=True)
    notes = models.CharField("Catatan", max_length=255, blank=True)
    is_cancelled = models.BooleanField("Dibatalkan", default=False)
    cancel_reason = models.CharField(max_length=255, blank=True)
    source_key = models.CharField(max_length=255, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["po_id", "line_no", "id"]
        constraints = [models.CheckConstraint(condition=Q(qty_ordered__gt=0), name="poline_qty_positive")]

    def __str__(self):
        return f"{self.type_code} × {self.qty_ordered}"

    @property
    def outstanding(self):
        if self.is_cancelled:
            return ZERO
        return max(self.qty_ordered - self.qty_received, ZERO)

    @property
    def status(self):
        if self.is_cancelled:
            return "cancelled"
        if self.qty_received <= 0:
            return "waiting"
        if self.qty_received < self.qty_ordered:
            return "partial"
        return "complete"

    @property
    def status_label(self):
        return {"cancelled": "Batal", "waiting": "Menunggu", "partial": "Datang sebagian",
                "complete": "Lengkap"}[self.status]


class Receipt(models.Model):
    """Barang masuk dari supplier (per surat jalan supplier)."""
    MANUAL, EXCEL, HISTORY = "manual", "excel", "history"
    SOURCE_CHOICES = [(MANUAL, "Input manual"), (EXCEL, "Upload Excel"), (HISTORY, "Riwayat (tanpa stok)")]

    number = models.CharField("Nomor", max_length=30, unique=True)
    date = models.DateField("Tanggal datang", db_index=True)
    supplier = models.CharField("Supplier", max_length=60, blank=True, db_index=True)
    supplier_doc = models.CharField("Surat jalan supplier", max_length=100, blank=True, db_index=True)
    notes = models.TextField("Catatan", blank=True)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=MANUAL)
    source_key = models.CharField(max_length=255, null=True, blank=True, unique=True)
    is_void = models.BooleanField(default=False)
    void_reason = models.TextField(blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Barang masuk"

    def __str__(self):
        return self.number


class ReceiptLine(models.Model):
    receipt = models.ForeignKey(Receipt, on_delete=models.CASCADE, related_name="lines")
    po_line = models.ForeignKey(PurchaseOrderLine, null=True, blank=True, on_delete=models.PROTECT, related_name="receipts")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.PROTECT, related_name="receipt_lines")
    type_code = models.CharField("Tipe", max_length=60, db_index=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="+")
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2)
    affects_stock = models.BooleanField("Menambah stok", default=True)
    booking = models.CharField("Booking / untuk customer", max_length=255, blank=True)
    notes = models.CharField("Catatan", max_length=255, blank=True)
    source_key = models.CharField(max_length=255, null=True, blank=True, unique=True)
    diff_note = models.CharField("Keterangan selisih", max_length=255, blank=True)

    class Meta:
        ordering = ["receipt_id", "id"]
        constraints = [models.CheckConstraint(condition=Q(qty__gt=0), name="receiptline_qty_positive")]

    def __str__(self):
        return f"{self.receipt.number} {self.type_code} {self.qty}"
