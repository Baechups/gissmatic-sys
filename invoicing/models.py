from django.conf import settings
from django.db import models
from django.db.models import F, Q

from sales.models import Sale


class Invoice(models.Model):
    """Invoice penjualan. Sejak v1.10.61 invoice dibuat per surat jalan (`delivery`, isinya barang & qty SJ itu) —
    1 penjualan bisa punya beberapa invoice bila dikirim parsial. delivery kosong = invoice semua barang (dibuat
    sebelum ada surat jalan / invoice lama). Nilai invoice disimpan (subtotal … total); pembayaran penjualan
    dialokasikan ke invoice terlama dulu (`invoicing.services.allocations`)."""
    sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="invoices", verbose_name="Penjualan")
    delivery = models.OneToOneField("delivery.Delivery", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="invoice", verbose_name="Surat jalan")
    subtotal = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    discount_total = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    shipping_cost = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    taxable_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    number = models.CharField("Nomor invoice", max_length=30, unique=True)
    invoice_date = models.DateField("Tanggal invoice", db_index=True)
    due_date = models.DateField("Jatuh tempo")
    company_snapshot = models.JSONField(default=dict)
    notes = models.TextField("Catatan", blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Invoice"
        constraints = [models.CheckConstraint(condition=Q(due_date__gte=F("invoice_date")), name="invoice_due_after_date")]

    def __str__(self):
        return self.number

    @property
    def currency(self):
        """Mata uang invoice = mata uang penjualannya (SGD / EUR)."""
        return self.sale.currency

    @property
    def amount_paid(self):
        """Bagian pembayaran penjualan untuk invoice ini (dialokasikan ke invoice terlama dulu)."""
        from .services import allocations
        return allocations(self.sale).get(self.pk, 0)

    @property
    def balance_due(self):
        return self.total - self.amount_paid

    @property
    def status_code(self):
        if self.sale.status == Sale.CANCELLED:
            return "cancelled"
        paid = self.amount_paid
        return Sale.PAID if paid >= self.total else (Sale.PARTIAL if paid > 0 else Sale.UNPAID)

    @property
    def status_label(self):
        return {
            "cancelled": "DIBATALKAN",
            Sale.UNPAID: "BELUM DIBAYAR",
            Sale.PARTIAL: "SEBAGIAN DIBAYAR",
            Sale.PAID: "LUNAS",
        }[self.status_code]


class NoInvoice(Invoice.DoesNotExist, AttributeError):
    """Sale.invoice tanpa invoice — perilaku sama dengan relasi 1-1 lama (getattr(..., None) / try-except)."""
