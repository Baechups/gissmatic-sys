"""Form penjualan gaya Quotation Desk: isian & harga margin sama dengan form penawaran."""
import datetime as dt
import uuid
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD, Fixtures
from pricing.models import PriceListItem

from .models import Sale


class SaleDeskTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        PriceListItem.objects.create(sku="PL-EUR-1", sku_key="PLEUR1", currency="EUR", price=D("100"))

    def post(self, **kw):
        d = {"desk": "1", "token": str(uuid.uuid4()), "number": "", "date": timezone.localdate().isoformat(),
             "customer": self.customer.pk, "warehouse": self.gsby.pk, "customer_name": "Contoh Pte Ltd",
             "address": "1 Jalan Contoh\nSingapore 123456", "attn": "Ms Lee", "email": "lee@example.com", "phone": "",
             "customer_po": "PO-77", "customer_po_date": "", "gst_on": "1", "currency": "SGD",
             "payment_term": "30 Days", "incoterms": "DAP Singapore", "margin_percent": "20", "discount_percent": "",
             "prepared_by": "Indoor Sales", "notes": "Partial shipment allowed.", "eur_rate": "1.52", "usd_rate": "1.15",
             "shipping_cost": "0", "action": "save",
             "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
             "lines-0-type_code": "PL-EUR-1", "lines-0-description": "Switch", "lines-0-qty": "3", "lines-0-unit_price": "",
             "lines-0-list_price": "100", "lines-0-list_currency": "EUR", "lines-0-stock_note": "7-8 working days",
             "lines-1-type_code": self.product.sku, "lines-1-description": "", "lines-1-qty": "1",
             "lines-1-unit_price": "500", "lines-1-stock_note": ""}
        d.update(kw)
        return d

    def test_form_page_looks_like_quotation_desk(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"))
        for text in ("Sales Transaction", "Commercial terms", "Part numbers", "Default rates", 'name="margin_percent"',
                     'name="usd_rate"', "Overseas", 'name="desk"', "Payment terms", "Transactions"):
            self.assertContains(r, text)

    def test_create_with_margin_price_gst_and_terms(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("sale_create"), self.post())
        s = Sale.objects.get()
        self.assertRedirects(r, reverse("sale_detail", args=[s.pk]))
        lines = list(s.lines.order_by("position"))
        self.assertEqual([l.unit_price for l in lines], [D("190.00"), D("500.00")])     # 100 × 1.52 ÷ 0.8
        self.assertEqual(lines[0].delivery_note, "7-8 working days")
        self.assertEqual(lines[0].product_name, "Switch")
        self.assertEqual((s.currency, s.tax_enabled, s.payment_term, s.incoterms, s.prepared_by, s.margin_percent),
                         ("SGD", True, "30 Days", "DAP Singapore", "Indoor Sales", D("20")))
        self.assertEqual((s.customer_name, s.customer_address, s.attn, s.customer_po),
                         ("Contoh Pte Ltd", "1 Jalan Contoh\nSingapore 123456", "Ms Lee", "PO-77"))
        self.assertEqual(s.subtotal, D("1070.00"))
        # ubah: USD tanpa GST → harga otomatis dihitung ulang, harga manual tetap
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertContains(r, 'value="PO-77"')
        r = self.client.post(reverse("sale_form", args=[s.pk]), self.post(currency="USD", gst_on="0"))
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual((s.currency, s.tax_enabled), ("USD", False))
        self.assertEqual(sorted(s.lines.values_list("unit_price", flat=True)), [D("143.75"), D("500.00")])
        # konfirmasi tidak menimpa nama/alamat yang diketik
        r = self.client.post(reverse("sale_form", args=[s.pk]), self.post(currency="USD", gst_on="0", action="confirm"))
        s.refresh_from_db()
        self.assertEqual((s.status, s.customer_name), (Sale.CONFIRMED, "Contoh Pte Ltd"))

    def test_item_outside_price_list_needs_a_price(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("sale_create"), self.post(**{"lines-0-type_code": "TIDAK-ADA-1",
                                                                   "lines-0-list_price": "", "lines-0-list_currency": ""}))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "TIDAK-ADA-1")
        self.assertFalse(Sale.objects.exists())

    def test_prefill_from_quotation(self):
        from quotations import services as qsv
        u = self.users["sales"]
        q, _ = qsv.save_quotation(u, {"date": dt.date(2026, 12, 10), "customer": self.customer, "customer_name": "Q Pte Ltd",
                                      "subject": "Quotation", "brand": "SIEMENS", "intro": "x", "city": "Singapore",
                                      "signer_name": "Sales", "currency": "EUR", "gst_on": False,
                                      "margin_percent": D("25"), "eur_rate": D("1.52"), "usd_rate": D("1.15"),
                                      "incoterms": "EXW Singapore", "payment_term": "60 Days", "customer_ref": "RFQ-9"},
                                  [{"product": self.product, "type_code": self.product.sku, "qty": D("2"),
                                    "unit_price": D("100"), "stock_note": "Ex-stock"}])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"), {"qtt": q.pk})
        for text in ('value="Q Pte Ltd"', 'value="RFQ-9"', 'value="EXW Singapore"', 'value="Ex-stock"', 'value="25"'):
            self.assertContains(r, text)
