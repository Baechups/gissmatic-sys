"""Retur penjualan & nota kredit (v1.9.94)."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q

ZERO = Decimal("0")


class SaleReturn(models.Model):
    """Nota kredit (NK) atas barang yang dikembalikan pelanggan."""
    DEDUCT, CREDIT, REFUND = "deduct", "credit", "refund"
    SETTLE_CHOICES = [(DEDUCT, "Potong tagihan"), (CREDIT, "Saldo kredit pelanggan"), (REFUND, "Refund (kas keluar)")]
    ACTIVE, CANCELLED = "active", "cancelled"
    STATUS_CHOICES = [(ACTIVE, "Aktif"), (CANCELLED, "Dibatalkan")]

    number = models.CharField("No. nota kredit", max_length=40, unique=True)
    date = models.DateField("Tanggal", db_index=True)
    sale = models.ForeignKey("sales.Sale", on_delete=models.PROTECT, related_name="returns", verbose_name="Penjualan")
    customer = models.ForeignKey("sales.Customer", on_delete=models.PROTECT, related_name="returns")
    warehouse = models.ForeignKey("core.Warehouse", on_delete=models.PROTECT, related_name="+", verbose_name="Gudang tujuan")
    reason = models.TextField("Alasan retur")
    settlement = models.CharField("Penyelesaian", max_length=10, choices=SETTLE_CHOICES)
    amount = models.DecimalField("Nilai nota kredit", max_digits=18, decimal_places=2)
    payment = models.OneToOneField("sales.Payment", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_note")
    cash_entry = models.OneToOneField("finance.CashEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_note")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ACTIVE, db_index=True)
    cancel_reason = models.TextField(blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Nota kredit"
        constraints = [models.CheckConstraint(condition=Q(amount__gte=0), name="salereturn_amount_non_negative")]

    def __str__(self):
        return self.number

    @property
    def currency(self):
        return self.sale.currency

    @property
    def is_active(self):
        return self.status == self.ACTIVE


class SaleReturnLine(models.Model):
    GOOD, DAMAGED = "good", "damaged"
    CONDITION_CHOICES = [(GOOD, "Bagus → masuk stok"), (DAMAGED, "Rusak → klaim garansi")]

    ret = models.ForeignKey(SaleReturn, on_delete=models.CASCADE, related_name="lines")
    sale_line = models.ForeignKey("sales.SaleLine", on_delete=models.PROTECT, related_name="return_lines")
    qty = models.DecimalField("Qty retur", max_digits=14, decimal_places=2)
    amount = models.DecimalField("Nilai", max_digits=18, decimal_places=2)
    condition = models.CharField("Kondisi", max_length=10, choices=CONDITION_CHOICES, default=GOOD)
    serial_numbers = models.TextField("Serial number", blank=True)

    class Meta:
        ordering = ["ret_id", "id"]
        constraints = [models.CheckConstraint(condition=Q(qty__gt=0), name="salereturnline_qty_positive")]

    @property
    def serial_list(self):
        return [s.strip() for s in self.serial_numbers.splitlines() if s.strip()]
