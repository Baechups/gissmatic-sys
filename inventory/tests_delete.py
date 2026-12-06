"""v1.10.15: hapus SKU — Gudang & Sales, hanya barang tanpa stok & tanpa riwayat transaksi."""
from django.test import TestCase
from django.urls import reverse

from core.models import AuditLog
from core.tests_base import Fixtures

from . import services
from .models import Product, StockLevel


class DeleteProductTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def setUp(self):
        self.free1 = Product.objects.create(sku="FREE-1", name="Bebas 1", unit="pcs")
        self.free2 = Product.objects.create(sku="FREE-2", name="Bebas 2", unit="pcs")
        services.ensure_levels(self.free1)                     # baris stok 0 tidak menghalangi
        self.hist = Product.objects.create(sku="HIST-1", name="Pernah ada stok", unit="pcs")
        services.stock_in(self.hist, self.gsby, 2, self.users["gudang"], "", "Masuk")
        services.stock_out(self.hist, self.gsby, 2, self.users["gudang"], "", "Keluar")   # stok 0, riwayat ada

    def bulk(self, user, ids):
        self.client.force_login(user)
        return self.client.post(reverse("product_bulk_delete"), {"ids": ids, "next": "/barang/?q=x"}, follow=True)

    def test_gudang_bulk_deletes_only_unused(self):
        r = self.bulk(self.users["gudang"], [self.free1.pk, self.free2.pk, self.hist.pk, self.product.pk])
        self.assertEqual(set(Product.objects.filter(sku__in=["FREE-1", "FREE-2", "HIST-1", "PLC-1"]).values_list("sku", flat=True)),
                         {"HIST-1", "PLC-1"})
        self.assertFalse(StockLevel.objects.filter(product_id=self.free1.pk).exists())
        self.assertContains(r, "2 barang dihapus: FREE-1, FREE-2.")
        self.assertContains(r, "2 barang dilewati: HIST-1 (riwayat stok), PLC-1 (masih ada stok, riwayat stok)")
        self.assertEqual(AuditLog.objects.filter(action="barang.hapus").count(), 2)
        self.assertEqual(AuditLog.objects.get(action="barang.hapus", data__sku="FREE-1").data["nama"], "Bebas 1")

    def test_sales_deletes_from_detail_karyawan_cannot(self):
        self.client.force_login(self.users["sales"])
        r = self.client.get(reverse("product_detail", args=[self.free1.pk]))
        self.assertContains(r, reverse("product_delete", args=[self.free1.pk]))
        r = self.client.post(reverse("product_delete", args=[self.free1.pk]))
        self.assertRedirects(r, reverse("product_list"), fetch_redirect_response=False)
        self.assertFalse(Product.objects.filter(pk=self.free1.pk).exists())
        self.assertEqual(self.bulk(self.users["karyawan"], [self.free2.pk]).status_code, 403)
        self.assertTrue(Product.objects.filter(pk=self.free2.pk).exists())

    def test_blocked_product_detail_explains_and_refuses(self):
        self.client.force_login(self.users["gudang"])
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertContains(r, "js-del-why")
        self.assertContains(r, "tidak bisa dihapus</b>: masih ada stok, riwayat stok")
        self.assertNotContains(r, reverse("product_delete", args=[self.product.pk]))
        r = self.client.post(reverse("product_delete", args=[self.product.pk]))
        self.assertRedirects(r, reverse("product_detail", args=[self.product.pk]), fetch_redirect_response=False)
        self.assertTrue(Product.objects.filter(pk=self.product.pk).exists())

    def test_list_checkboxes(self):
        self.client.force_login(self.users["sales"])
        r = self.client.get(reverse("product_list"))
        self.assertContains(r, f'value="{self.free1.pk}" form="pdel"')
        self.assertNotContains(r, f'value="{self.product.pk}" form="pdel"')
        self.assertContains(r, "Tidak bisa dihapus: masih ada stok, riwayat stok")
        self.client.force_login(self.users["karyawan"])
        self.assertEqual(self.client.get(reverse("product_list")).status_code, 403)

    def test_all_relations_checked_including_hidden(self):
        """Relasi dengan related_name="+" (penawaran, SJ, PO supplier) juga ikut dicek."""
        from .deletion import LABELS, _relations
        names = {f.related_model.__name__ for f in _relations()}
        self.assertTrue({"QuotationLine", "DeliveryLine", "SupplierPOLine", "SaleLine"} <= names)
        self.assertEqual(names - set(LABELS), set())          # setiap relasi punya label yang jelas
