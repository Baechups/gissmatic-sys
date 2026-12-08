"""Invoice per surat jalan (v1.10.61): kirim parsial → tiap SJ ditagih dengan invoice sendiri."""
import io
from decimal import Decimal

import openpyxl
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures
from delivery.services import create_delivery, update_delivery, void_delivery
from sales import services
from sales.receivables import item

from .services import create_invoice


class InvoicePerDeliveryTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def sale(self):
        h = {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby, "tax_enabled": False,
             "customer_po": "PO-1", "notes": "", "shipping_cost": Decimal("10000")}
        lines = [{"product": self.product, "qty": Decimal("2"), "unit_price": Decimal("100000"), "discount_percent": 0},
                 {"product": self.product2, "qty": Decimal("3"), "unit_price": Decimal("1001"), "discount_percent": 0}]
        s, _ = services.save_draft(self.users["sales"], h, lines)
        s, _ = services.confirm_sale(s.pk, self.users["sales"])
        return s

    def ship(self, s, qtys):
        lines = [{"sale_line": l, "qty": Decimal(q), "serial_numbers": ""} for l, q in zip(s.lines.all(), qtys)]
        d, _ = create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()}, lines)
        return d

    def inv(self, s, d=None, **kw):
        kw.setdefault("tax_enabled", True)
        kw.setdefault("tax_rate", Decimal("11"))
        return create_invoice(s.pk, self.users["admin"], timezone.localdate(), delivery_id=d.pk if d else None, **kw)[0]

    def test_partial_deliveries_get_own_invoices(self):
        s = self.sale()
        d1 = self.ship(s, ["2", "1"])
        d2 = self.ship(s, ["0", "2"])
        with self.assertRaises(BusinessError):                  # > 1 SJ → wajib pilih SJ
            self.inv(s)
        i1 = self.inv(s, d1)
        self.assertEqual((i1.subtotal, i1.shipping_cost, i1.taxable_amount), (Decimal("201001"), Decimal("10000"),
                                                                               Decimal("211001")))
        self.assertEqual(i1.tax_amount, Decimal("23210.11"))
        with self.assertRaises(BusinessError):                  # GST harus sama dengan invoice pertama
            self.inv(s, d2, tax_enabled=False)
        i2 = self.inv(s, d2)
        s.refresh_from_db()
        self.assertEqual(i1.total + i2.total, s.total)          # invoice terakhir menampung sisa pembulatan
        self.assertEqual(i2.shipping_cost, 0)
        self.assertEqual(self.inv(s, d2).pk, i2.pk)             # idempoten per SJ

        # pembayaran dialokasikan ke invoice terlama dulu
        services.add_payment(s.pk, self.users["admin"], timezone.localdate(), i1.total, "transfer", "", "", None)
        i1.refresh_from_db(); i2.refresh_from_db()
        self.assertEqual((i1.status_code, i2.status_code), ("paid", "unpaid"))
        s.refresh_from_db()
        self.assertEqual(s.open_invoice.pk, i2.pk)
        self.assertEqual(item(s)["invoice"].pk, i2.pk)

        # faktur Excel: hanya barang SJ itu, NO = nomor SJ
        self.client.login(username="admin", password=PASSWORD)
        ws = openpyxl.load_workbook(io.BytesIO(self.client.get(reverse("invoice_xlsx", args=[i2.pk])).content)).active
        self.assertEqual(ws["L2"].value, d2.number)
        self.assertEqual(ws["E9"].value, "KBL-1")
        self.assertIsNone(ws["E10"].value)
        r = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(r, i1.number)
        self.assertContains(r, i2.number)

        # SJ ber-invoice tidak boleh dibatalkan / diubah qty-nya
        with self.assertRaises(BusinessError):
            void_delivery(d2.pk, self.users["gudang"], "Salah kirim barang")
        with self.assertRaises(BusinessError):
            update_delivery(self.users["gudang"], d2.pk, {}, [{"sale_line": l, "qty": Decimal("1"), "serial_numbers": ""}
                                                              for l in s.lines.all()][1:])

    def test_single_delivery_and_before_shipping_like_before(self):
        s = self.sale()
        i = self.inv(s)                                          # belum ada SJ → invoice semua barang
        s.refresh_from_db()
        self.assertIsNone(i.delivery)
        self.assertEqual(i.total, s.total)
        self.assertEqual(s.invoice.pk, i.pk)

        s2 = self.sale()
        d = self.ship(s2, ["2", "3"])
        i2 = self.inv(s2)                                       # 1 SJ → otomatis invoice SJ itu
        s2.refresh_from_db()
        self.assertEqual((i2.delivery_id, i2.total), (d.pk, s2.total))
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("invoice_create", args=[s2.pk]) + f"?sj={d.pk}")
        self.assertRedirects(r, reverse("invoice_detail", args=[i2.pk]), fetch_redirect_response=False)
