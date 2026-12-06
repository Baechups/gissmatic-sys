"""v1.10.14: barang non-stok (dibuat otomatis dari penjualan/penawaran) bisa dijadikan barang stok."""
from django.test import TestCase
from django.urls import reverse

from core.models import AuditLog
from core.tests_base import Fixtures

from .models import Category, Product, StockLevel


class NonStockToStockTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.ns = Product.objects.create(sku="ATV320U55N4C", name="ATV320U55N4C", unit="pcs", track_stock=False)
        cls.cat = Category.objects.create(name="SCHNEIDER")

    def setUp(self):
        self.client.force_login(self.users["gudang"])

    def data(self, **kw):
        d = {"sku": "atv320u55n4c", "name": "Altivar 320 5.5kW", "category": self.cat.pk, "unit": "pcs",
             "min_stock": "0", "description": "", "stock_note": "", "is_active": "on"}
        d.update(kw)
        return d

    def test_add_existing_nonstock_asks_then_converts(self):
        r = self.client.post(reverse("product_create"), self.data())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "sudah ada sebagai barang non-stok")
        self.assertContains(r, 'name="takeover" value="1" checked')
        self.assertContains(r, "Jadikan barang stok &amp; simpan")
        self.assertFalse(Product.objects.get(pk=self.ns.pk).track_stock)
        r = self.client.post(reverse("product_create"), self.data(takeover="1"))
        self.assertRedirects(r, reverse("product_detail", args=[self.ns.pk]), fetch_redirect_response=False)
        p = Product.objects.get(pk=self.ns.pk)
        self.assertTrue(p.track_stock)
        self.assertEqual((p.sku, p.name, p.category), ("ATV320U55N4C", "Altivar 320 5.5kW", self.cat))
        self.assertEqual(Product.objects.filter(sku__iexact="ATV320U55N4C").count(), 1)
        self.assertTrue(StockLevel.objects.filter(product=p, warehouse=self.gsby).exists())
        self.assertEqual(AuditLog.objects.get(action="barang.jadi_stok").data["sesudah"]["track_stock"], "True")
        self.assertContains(self.client.get(reverse("product_list"), {"q": "ATV320"}), "Altivar 320 5.5kW")

    def test_add_existing_stock_sku_still_refused(self):
        r = self.client.post(reverse("product_create"), self.data(sku="plc-1", takeover="1"))
        self.assertContains(r, "SKU sudah dipakai barang lain.")
        self.assertNotContains(r, 'name="takeover"')
        self.assertEqual(Product.objects.get(sku="PLC-1").name, "PLC Uji")

    def test_edit_nonstock_checkbox_makes_it_stock(self):
        r = self.client.get(reverse("product_edit", args=[self.ns.pk]))
        self.assertContains(r, 'name="track_stock"')
        self.client.post(reverse("product_edit", args=[self.ns.pk]), self.data(sku="ATV320U55N4C"))
        self.assertFalse(Product.objects.get(pk=self.ns.pk).track_stock)            # tanpa centang tetap non-stok
        self.client.post(reverse("product_edit", args=[self.ns.pk]), self.data(sku="ATV320U55N4C", track_stock="on"))
        self.assertTrue(Product.objects.get(pk=self.ns.pk).track_stock)
        # barang stok: tidak ada pilihan kembali ke non-stok
        r = self.client.get(reverse("product_edit", args=[self.ns.pk]))
        self.assertNotContains(r, 'name="track_stock"')
        self.client.post(reverse("product_edit", args=[self.ns.pk]), self.data(sku="ATV320U55N4C"))
        self.assertTrue(Product.objects.get(pk=self.ns.pk).track_stock)

    def test_search_mentions_matching_nonstock(self):
        r = self.client.get(reverse("product_list"), {"q": "ATV320U55"})
        self.assertContains(r, "barang <b>non-stok</b>")
        self.assertContains(r, "?status=nonstock&q=ATV320U55")
        self.assertNotContains(self.client.get(reverse("product_list"), {"q": "PLC"}), "barang <b>non-stok</b>")
        r = self.client.get(reverse("product_list"), {"q": "ATV320U55", "status": "nonstock"})
        self.assertNotContains(r, "barang <b>non-stok</b>")
        self.assertContains(r, "ATV320U55N4C")
