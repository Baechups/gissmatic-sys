"""Klaim garansi (RMA): barang rusak dari pelanggan → principal → kembali ke pelanggan (v1.9.94)."""
from django.conf import settings
from django.db import models


class Claim(models.Model):
    RECEIVED, CHECKING, AT_PRINCIPAL, RETURNED, DONE = "received", "checking", "principal", "returned", "done"
    STATUS_CHOICES = [(RECEIVED, "Diterima dari pelanggan"), (CHECKING, "Dicek"), (AT_PRINCIPAL, "Di principal"),
                      (RETURNED, "Kembali dari principal"), (DONE, "Selesai — diserahkan ke pelanggan")]
    REPLACED, REPAIRED, REJECTED = "replaced", "repaired", "rejected"
    RESULT_CHOICES = [(REPLACED, "Diganti baru"), (REPAIRED, "Diperbaiki"), (REJECTED, "Ditolak (tidak garansi)")]

    number = models.CharField("No. klaim", max_length=30, unique=True)
    date = models.DateField("Tanggal terima", db_index=True)
    branch = models.ForeignKey("core.Branch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                               verbose_name="Cabang")
    customer = models.ForeignKey("sales.Customer", on_delete=models.PROTECT, related_name="claims", verbose_name="Pelanggan")
    product = models.ForeignKey("inventory.Product", on_delete=models.PROTECT, related_name="claims", verbose_name="Barang")
    serial = models.CharField("Serial number", max_length=60, blank=True, db_index=True)
    qty = models.DecimalField("Qty", max_digits=14, decimal_places=2, default=1)
    sale = models.ForeignKey("sales.Sale", null=True, blank=True, on_delete=models.SET_NULL, related_name="claims",
                             verbose_name="Penjualan asal")
    delivered_on = models.DateField("Tanggal kirim (SJ)", null=True, blank=True)
    warranty_until = models.DateField("Garansi sampai", null=True, blank=True)
    complaint = models.TextField("Keluhan / kerusakan")
    status = models.CharField("Status", max_length=12, choices=STATUS_CHOICES, default=RECEIVED, db_index=True)
    principal = models.CharField("Principal / supplier", max_length=120, blank=True)
    principal_ref = models.CharField("No. RMA principal", max_length=60, blank=True)
    sent_on = models.DateField("Dikirim ke principal", null=True, blank=True)
    result = models.CharField("Hasil", max_length=10, choices=RESULT_CHOICES, blank=True)
    new_serial = models.CharField("SN pengganti", max_length=60, blank=True)
    closed_on = models.DateField("Diserahkan ke pelanggan", null=True, blank=True)
    notes = models.TextField("Catatan", blank=True)
    sale_return = models.ForeignKey("returns.SaleReturn", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="claims", verbose_name="Dari retur")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Klaim garansi"

    def __str__(self):
        return self.number

    @property
    def in_warranty(self):
        return self.warranty_until is None or self.date <= self.warranty_until


class ClaimLog(models.Model):
    """Riwayat perubahan status klaim."""
    claim = models.ForeignKey(Claim, on_delete=models.CASCADE, related_name="logs")
    status = models.CharField(max_length=12, choices=Claim.STATUS_CHOICES)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
