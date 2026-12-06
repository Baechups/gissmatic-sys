from decimal import Decimal

from django.conf import settings
from django.db import models


class PriceListItem(models.Model):
    """Harga P1 dari principal. Satu SKU = satu harga terbaru (impor berikutnya menimpa)."""
    EUR, IDR = "EUR", "IDR"
    CURRENCY_CHOICES = [(EUR, "EUR"), (IDR, "Rupiah")]

    sku = models.CharField("Type / Material ID", max_length=60)
    sku_key = models.CharField(max_length=60, unique=True)  # tanpa spasi/tanda hubung, huruf besar
    brand = models.CharField("Merek", max_length=30, default="SIEMENS", db_index=True)
    currency = models.CharField("Mata uang", max_length=3, choices=CURRENCY_CHOICES, default=EUR)
    price = models.DecimalField("Harga P1", max_digits=18, decimal_places=4)
    moq = models.CharField("MOQ", max_length=20, blank=True)
    group_code = models.CharField("Grup", max_length=10, blank=True)
    coo = models.CharField("COO", max_length=40, blank=True)
    ex_work = models.CharField("Ex-work", max_length=20, blank=True)
    description = models.CharField("Keterangan", max_length=200, blank=True)
    note = models.CharField("Catatan", max_length=200, blank=True)
    source = models.CharField("Sumber", max_length=120, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sku"]
        verbose_name = "Harga P1"

    def __str__(self):
        return f"{self.sku} {self.currency} {self.price}"

    def as_json(self):
        # format "f" agar tidak jadi notasi ilmiah (2403120 → "2403120", bukan "2.40312E+6")
        p = self.price.normalize() if self.price == self.price.to_integral() else self.price
        return {"p1": format(p, "f"),
                "cur": self.currency, "src": self.source, "brand": self.brand, "note": self.note,
                "desc": self.description}


ZERO = Decimal("0")
