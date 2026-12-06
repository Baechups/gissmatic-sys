"""Kolom Terjual di daftar Stok & panel Terjual di detail barang (v1.10.70)."""
import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD, Fixtures
from sales import services as ssv

from . import sold
from .models import Product


class SoldTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def sale(self, qty, date=None, confirm=True, customer=None):
        h = {"date": date or timezone.localdate(), "customer": customer or self.customer, "warehouse": self.gsby,
             "customer_po": "", "notes": ""}
        s, _ = ssv.save_draft(self.users["sales"], h, [{"product": self.product, "qty": Decimal(qty),
                                                        "unit_price": Decimal("1000"), "discount_percent": 0}])
        if confirm:
            s, _ = ssv.confirm_sale(s.pk, self.users["sales"])
        return s

    def test_sold_counts_confirmed_only(self):
        today = timezone.localdate()
        self.sale("2")
        self.sale("1")
        self.sale("5", confirm=False)                                  # draft tidak dihitung
        c = self.sale("1")
        ssv.cancel_sale(c.pk, self.users["sales"], "uji batal")        # batal tidak dihitung
        self.sale("4", date=today.replace(year=today.year - 1))        # tahun lalu: hanya "Semua"
        p = sold.annotate(Product.objects.filter(pk=self.product.pk), "year").get()
        self.assertEqual(p.sold, Decimal("3"))
        self.assertEqual(sold.annotate(Product.objects.filter(pk=self.product2.pk), "year").get().sold, 0)
        sm = sold.summary(self.product)
        self.assertEqual((sm["month"], sm["year"], sm["all"]), (Decimal("3"), Decimal("3"), Decimal("7")))
        self.assertEqual(sold.start("30d", today), today - dt.timedelta(days=29))

        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("product_list") + "?sort=sold&sold=all")
        self.assertContains(r, "Terjual")
        self.assertEqual(r.context["page"][0].pk, self.product.pk)    # terjual terbanyak di atas
        self.assertEqual(r.context["page"][0].sold, Decimal("7"))
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertEqual(r.context["sold"]["all"], Decimal("7"))
        r = self.client.get(reverse("product_list") + "?export=xlsx")
        self.assertEqual(r.status_code, 200)

    def test_sold_by_customer(self):
        from sales.models import Customer
        other = Customer.objects.create(name="CV Lain", address="Surabaya")
        self.sale("2")
        s2 = self.sale("1")
        last = self.sale("5", customer=other)
        rows = sold.by_customer(self.product, "year", self.users["admin"])
        self.assertEqual([(r["name"], r["qty"], r["n"]) for r in rows],
                         [("CV Lain", Decimal("5"), 1), ("PT Pelanggan", Decimal("3"), 2)])
        self.assertEqual((rows[1]["last_id"], rows[0]["last_id"]), (s2.pk, last.pk))
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("product_detail", args=[self.product.pk]) + "?cust=all")
        self.assertContains(r, "Terjual ke pelanggan")
        self.assertContains(r, reverse("sale_detail", args=[last.pk]))
        self.assertContains(r, "Nilai (DPP)")
        self.client.login(username="gudang", password=PASSWORD)          # gudang: tanpa kolom nilai
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertContains(r, "CV Lain")
        self.assertNotContains(r, "Nilai (DPP)")
