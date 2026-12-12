"""Barang di luar katalog & price list di Transaksi Penjualan → barang non-stok (tidak masuk / tidak mengurangi stok)."""
import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD, Fixtures
from delivery import services as dsv
from inventory.models import Product, StockLevel, StockMovement
from quotations import services as qsv
from quotations import tests as qt

from . import services
from .models import Sale


class NonStockSaleTests(Fixtures, TestCase):
    header = qt.QuotationTests.header      # helper saja (bukan subclass)
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def data(self, **kw):
        d = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
             "warehouse": self.gsby.pk, "customer_po": "", "notes": "", "shipping_cost": "0",
             "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
             "lines-0-product": "JASA-SETTING-INV", "lines-0-free_name": "Jasa setting inverter 2 hari", "lines-0-free_kind": "jasa",
             "lines-0-qty": "1", "lines-0-unit_price": "2500000", "lines-0-discount_percent": "0",
             "lines-1-product": self.product.sku, "lines-1-qty": "2", "lines-1-unit_price": "1000",
             "lines-1-discount_percent": "0", "action": "confirm"}
        d.update(kw)
        return d

    def test_free_item_saved_as_nonstock_and_delivery_skips_stock(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("sale_create"), self.data())
        self.assertEqual(r.status_code, 302)
        s = Sale.objects.get()
        self.assertEqual(s.status, Sale.CONFIRMED)
        p = Product.objects.get(sku="JASA-SETTING-INV")
        self.assertFalse(p.track_stock)
        self.assertEqual(s.lines.get(product=p).product_name, "Jasa setting inverter 2 hari")
        self.assertEqual(s.total, Decimal("2502000"))
        # tidak tampil di Barang & Stok; tampil bila filter Non-stok
        self.client.login(username="gudang", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("product_list")), "JASA-SETTING-INV")
        self.assertContains(self.client.get(reverse("product_list"), {"status": "nonstock"}), "JASA-SETTING-INV")
        # surat jalan: barang non-stok tidak mengurangi stok, barang biasa tetap
        free_line, plc_line = s.lines.get(product=p), s.lines.get(product=self.product)
        self.assertEqual(self.client.get(reverse("delivery_create", args=[s.pk])).status_code, 200)
        r = self.client.post(reverse("delivery_create", args=[s.pk]), {
            "token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "warehouse": self.gsby.pk,
            "ship_to_name": "PT X", f"qty-{free_line.pk}": "1", f"qty-{plc_line.pk}": "2"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(StockMovement.objects.filter(product=p).exists())
        self.assertFalse(StockLevel.objects.filter(product=p, qty__gt=0).exists())
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, Decimal("8"))
        # batal surat jalan → stok tetap terpotong (v1.9.88: dipotong saat konfirmasi), barang non-stok tanpa pergerakan
        from delivery.models import Delivery
        dsv.void_delivery(Delivery.objects.get().pk, self.users["gudang"], "salah kirim")
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, Decimal("8"))
        self.assertFalse(StockMovement.objects.filter(product=p).exists())

    def test_name_required_fallback_and_quotation_free_item_not_skipped(self):
        # tanpa nama → nama = kode yang diketik
        self.client.login(username="sales", password=PASSWORD)
        self.client.post(reverse("sale_create"), self.data(**{"lines-0-product": "KABEL-CUSTOM", "lines-0-free_name": "",
                                                               "action": ""}))
        self.assertEqual(Product.objects.get(sku="KABEL-CUSTOM").name, "KABEL-CUSTOM")
        # penawaran berisi barang bebas → dijadikan penjualan, tidak dilewati
        q, _ = qsv.save_quotation(self.users["sales"], self.header(), [
            self.line(), self.line(product=None, type_code="PANEL-KHUSUS", description="Panel custom 1x2m", uom="SET")])
        sale, skipped, _ = qsv.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertEqual(skipped, [])
        p = Product.objects.get(sku="PANEL-KHUSUS")
        self.assertEqual((p.track_stock, p.name, p.unit), (True, "Panel custom 1x2m", "set"))   # v1.10.12: bagian Material = barang stok
        self.assertEqual(sale.lines.count(), 2)
        # form "Penjualan baru dari QTT" juga membawa barang bebas
        q2, _ = qsv.save_quotation(self.users["sales"], self.header(), [
            self.line(product=None, type_code="JASA-X", description="Jasa troubleshooting")])
        r = self.client.get(reverse("sale_create"), {"qtt": q2.pk})
        f = r.context["lines"].forms[0]
        self.assertEqual((f["type_code"].value(), f["description"].value()), ("JASA-X", "Jasa troubleshooting"))
        # salin draft tetap memakai barang non-stok yang sama (tidak dibuat ulang)
        new = services.copy_to_draft(sale.pk, self.users["sales"])
        self.assertEqual(Product.objects.filter(sku="PANEL-KHUSUS").count(), 1)
        self.assertEqual(new.lines.count(), 2)

    def test_free_item_default_is_stock_item_with_indent_and_sj_warning(self):
        """v1.10.12: barang brand lain di luar katalog = barang stok (bukan jasa): SJ, tab indent, peringatan di form SJ."""
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("sale_create"), self.data(**{
            "lines-0-product": "E3Z-D61 2M", "lines-0-free_name": "OMRON Photoelectric Sensor", "lines-0-free_kind": "",
            "lines-0-qty": "5"}))
        self.assertEqual(r.status_code, 302)
        s = Sale.objects.get()
        p = Product.objects.get(sku="E3Z-D61 2M")
        self.assertEqual((p.track_stock, p.name, s.service_only), (True, "OMRON Photoelectric Sensor", False))
        self.assertEqual(StockLevel.objects.get(product=p, warehouse=self.gsby).qty, Decimal("0"))   # indent: tak minus
        self.assertEqual({l.product_sku: l.waiting for l in dsv.indent_lines()}, {"E3Z-D61 2M": Decimal("5")})
        # form SJ: barang yang menunggu qty 0 + peringatan; barang ready tetap penuh
        self.client.login(username="gudang", password=PASSWORD)
        page = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertEqual(page.context["waiting_count"], 1)
        it = {i["line"].product_sku: i for i in page.context["items"]}
        self.assertEqual((it["E3Z-D61 2M"]["qty"], it[self.product.sku]["qty"]), ("0", "2"))
        self.assertContains(page, "1 barang belum tersedia semua")
        self.assertRegex(page.content.decode(), r'data-avail="0(\.0+)?" data-sku="E3Z-D61 2M"')
        self.assertNotContains(page, "transaksi lama")
        # pilih "Jasa / biaya" → tetap non-stok seperti dulu
        self.client.login(username="sales", password=PASSWORD)
        self.client.post(reverse("sale_create"), self.data(**{"lines-0-product": "JASA-PASANG", "lines-0-free_name": "Jasa pasang",
                                                               "lines-0-free_kind": "jasa", "lines-TOTAL_FORMS": "1"}))
        self.assertFalse(Product.objects.get(sku="JASA-PASANG").track_stock)

    def test_free_item_named_jasa_defaults_to_service(self):
        """Kode diawali JASA/BIAYA/ONGKOS/SERVICE tanpa pilihan → jasa (non-stok)."""
        from .services import looks_like_service
        self.assertTrue(looks_like_service("JASA-PROG") and looks_like_service("", "Biaya kirim") and looks_like_service("service visit"))
        self.assertFalse(looks_like_service("E3Z-D61", "OMRON sensor"))
        self.client.login(username="sales", password=PASSWORD)
        self.client.post(reverse("sale_create"), self.data(**{"lines-0-product": "JASA-KALIBRASI", "lines-0-free_kind": "",
                                                               "lines-TOTAL_FORMS": "1"}))
        self.assertFalse(Product.objects.get(sku="JASA-KALIBRASI").track_stock)
