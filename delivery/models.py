from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import Warehouse
from inventory.models import Product
from sales.models import Customer, Sale, SaleLine


class Delivery(models.Model):
    """Surat jalan ke customer (boleh kirim sebagian). Stok barang ready sudah dikurangi saat penjualan dikonfirmasi
    (v1.9.88); barang indent (v1.10.40) & pesanan lama stoknya berkurang di surat jalan (tidak boleh minus)."""

    number = models.CharField("Nomor", max_length=30, unique=True)
    date = models.DateField("Tanggal kirim", db_index=True)
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="deliveries", verbose_name="Penjualan")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="+", verbose_name="Gudang asal")
    ship_to_name = models.CharField("Kepada", max_length=200)
    ship_to_address = models.TextField("Alamat kirim", blank=True)
    attn = models.CharField("Attn / penerima", max_length=100, blank=True)
    phone = models.CharField("Telp", max_length=60, blank=True)
    customer_po = models.CharField("No. PO customer", max_length=60, blank=True)
    vehicle = models.CharField("Kendaraan / ekspedisi", max_length=100, blank=True)
    notes = models.TextField("Catatan", blank=True)
    is_void = models.BooleanField(default=False)
    void_reason = models.TextField(blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    voided_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.UUIDField(null=True, blank=True, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Surat jalan"

    def __str__(self):
        return self.number


class DeliveryLine(models.Model):
    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name="lines")
    sale_line = models.ForeignKey(SaleLine, on_delete=models.PROTECT, related_name="delivery_lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="+")
    product_sku = models.CharField(max_length=60)
    product_name = models.CharField(max_length=500)
    unit = models.CharField(max_length=20)
    qty = models.DecimalField("Qty kirim", max_digits=14, decimal_places=2)
    serial_numbers = models.TextField("Serial number", blank=True)
    # True bila stok baris ini sudah dikurangi saat konfirmasi penjualan (alur lama, sebelum v1.8)
    stock_taken_at_confirm = models.BooleanField(default=False)

    class Meta:
        # Urut sesuai baris penjualan/penawaran (v1.10.49) — baris dibuat urut product_id (urutan kunci stok)
        ordering = ["delivery_id", "sale_line__position", "sale_line_id", "id"]
        constraints = [models.CheckConstraint(condition=Q(qty__gt=0), name="deliveryline_qty_positive")]

    @property
    def serial_list(self):
        return [s for s in self.serial_numbers.splitlines() if s.strip()]


class SerialNumber(models.Model):
    """Indeks serial number untuk pelacakan garansi."""
    serial = models.CharField("Serial number", max_length=60, db_index=True)
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="serials")
    delivery_line = models.ForeignKey(DeliveryLine, on_delete=models.CASCADE, related_name="serials")
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="+")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="+")
    delivered_on = models.DateField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-delivered_on", "serial"]
        constraints = [models.UniqueConstraint(fields=["product", "serial"], condition=Q(is_active=True),
                                               name="uniq_active_serial_per_product")]

    def __str__(self):
        return self.serial
