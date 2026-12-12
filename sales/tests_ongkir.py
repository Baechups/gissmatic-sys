"""Ongkir per barang di Transaksi Penjualan (seperti penawaran): internal, sudah termasuk di harga satuan."""
import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD, Fixtures
from quotations import services as qsv
from quotations import tests as qt

from . import services
from .models import Sale


class SaleShipPerUnitTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def data(self, **kw):
        d = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
             "warehouse": self.gsby.pk, "customer_po": "", "notes": "", "shipping_cost": "0",
             "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
             "lines-0-product": self.product.sku, "lines-0-qty": "2", "lines-0-unit_price": "8160000",
             "lines-0-discount_percent": "0", "lines-0-ship_per_unit": "150000"}
        d.update(kw)
        return d

    def test_ship_per_unit_saved_in_price_and_header_ship_hidden(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"))
        self.assertContains(r, 'name="shipping_cost" value="0"')
        self.assertContains(r, "-ship_per_unit")                # ongkir/pc tersimpan per barang (tersembunyi)
        self.assertNotContains(r, "Ditambahkan ke total")
        self.assertEqual(self.client.post(reverse("sale_create"), self.data()).status_code, 302)
        s = Sale.objects.get()
        l = s.lines.get()
        self.assertEqual((l.ship_per_unit, l.unit_price), (Decimal("150000"), Decimal("8160000")))
        self.assertEqual((s.shipping_cost, s.total), (Decimal("0"), Decimal("16320000")))   # tidak ditambah dua kali
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "termasuk ongkir")
        # ubah draft: ongkir per pc ikut terisi lagi
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertEqual(str(r.context["lines"].forms[0]["ship_per_unit"].value()), "150000")
        # salin draft membawa ongkir per pc
        self.assertEqual(services.copy_to_draft(s.pk, self.users["sales"]).lines.get().ship_per_unit, Decimal("150000"))

    def test_old_header_shipping_still_shown(self):
        s, _ = services.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                         "warehouse": self.gsby, "shipping_cost": Decimal("50000")},
                                   [{"product": self.product, "qty": Decimal("1"), "unit_price": Decimal("1000")}])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertContains(r, 'name="shipping_cost" value="50000"')      # ongkir lama tetap tersimpan


class QuotationToSaleShipTests(Fixtures, TestCase):
    header = qt.QuotationTests.header      # helper saja (bukan subclass, agar tes penawaran tidak ikut terulang)
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_quotation_ship_per_unit_carried_to_sale(self):
        q, _ = qsv.save_quotation(self.users["sales"], self.header(),
                                  [self.line(unit_price=Decimal("14440000"), ship_per_unit=Decimal("2000"))])
        sale, _, _ = qsv.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        l = sale.lines.get()
        self.assertEqual((l.unit_price, l.ship_per_unit), (Decimal("14440000"), Decimal("2000")))
        # lewat form "Penjualan baru" dari QTT
        q2, _ = qsv.save_quotation(self.users["sales"], self.header(),
                                   [self.line(unit_price=Decimal("1000"), ship_per_unit=Decimal("300"))])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"), {"qtt": q2.pk})
        self.assertEqual(str(r.context["lines"].forms[0]["ship_per_unit"].value()), "300")
