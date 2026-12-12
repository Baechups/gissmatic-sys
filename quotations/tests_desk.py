"""Form penawaran barang gaya "Quotation Desk": mata uang per penawaran (SGD/EUR/USD), harga dari margin,
GST dari lokasi pelanggan, dan penjualan yang ikut mata uang penawarannya."""
import datetime as dt
import uuid
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from core.models import CompanySetting
from core.money import fx, sgd_rate, to_sgd
from core.tests_base import PASSWORD, Fixtures
from pricing.models import PriceListItem

from . import services
from .models import Quotation


class DeskTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        PriceListItem.objects.create(sku="PL-EUR-1", sku_key="PLEUR1", currency="EUR", price=D("100"))

    def header(self, **kw):
        h = {"date": dt.date(2026, 12, 10), "customer": self.customer, "customer_name": "Contoh Pte Ltd",
             "subject": "Quotation", "brand": "SIEMENS", "intro": "x", "city": "Singapore", "signer_name": "Sales",
             "currency": "SGD", "gst_on": True, "margin_percent": D("20"), "eur_rate": D("1.52"), "usd_rate": D("1.15"),
             "validity_days": 30, "incoterms": "DAP Singapore", "payment_term": "30 Days"}
        h.update(kw)
        return h

    def base_line(self, **kw):
        l = {"type_code": "PL-EUR-1", "description": "Switch", "qty": D("3"), "list_price": D("100"), "list_currency": "EUR"}
        l.update(kw)
        return l

    def test_fx_three_currencies(self):
        self.assertEqual(fx("EUR", "USD", D("1.52"), D("1.15")), D("1.15"))
        self.assertEqual(fx("EUR", "SGD", D("1.52"), D("1.15")), D("1.52"))
        self.assertEqual(round(fx("SGD", "USD", D("1.5"), D("1.2")), 4), D("0.8000"))
        self.assertEqual(fx("EUR", "USD", D("1.52"), None), 0)
        self.assertEqual(round(sgd_rate("USD", D("1.5"), D("1.2")), 4), D("1.2500"))
        self.assertEqual(to_sgd(D("100"), "USD", D("1.25")), D("125.00"))

    def test_margin_price_per_currency(self):
        u = self.users["sales"]
        q, _ = services.save_quotation(u, self.header(), [self.base_line()])
        self.assertEqual(q.lines.get().unit_price, D("190.00"))             # 100 × 1.52 ÷ 0.8
        self.assertEqual((q.subtotal, q.tax_amount, q.total_incl_tax), (D("570.00"), D("51.30"), D("621.30")))
        self.assertEqual(q.valid_until_date, dt.date(2027, 1, 9))
        q, _ = services.save_quotation(u, self.header(currency="USD"), [self.base_line()])
        self.assertEqual(q.lines.get().unit_price, D("143.75"))             # 100 × 1.15 ÷ 0.8
        q, _ = services.save_quotation(u, self.header(currency="EUR", gst_on=False, discount_percent=D("10")),
                                       [self.base_line()])
        self.assertEqual(q.lines.get().unit_price, D("112.50"))             # 100 ÷ 0.8 × 0.9
        self.assertEqual((q.tax_amount, q.total_incl_tax), (D("0"), D("337.50")))

    def test_empty_price_comes_from_price_list_or_is_refused(self):
        u = self.users["sales"]
        q, _ = services.save_quotation(u, self.header(), [{"type_code": "PL-EUR-1", "qty": D("1")}])
        l = q.lines.get()
        self.assertEqual((l.unit_price, l.list_price, l.list_currency), (D("190.00"), D("100"), "EUR"))
        with self.assertRaises(BusinessError):
            services.save_quotation(u, self.header(), [{"type_code": "TIDAK-ADA", "qty": D("1")}])
        # harga diketik sendiri tidak ditimpa
        q, _ = services.save_quotation(u, self.header(), [self.base_line(unit_price=D("250"))])
        self.assertEqual(q.lines.get().unit_price, D("250.00"))

    def test_sale_follows_quotation_currency_and_gst(self):
        u = self.users["sales"]
        q, _ = services.save_quotation(u, self.header(currency="USD"),
                                       [{"product": self.product, "type_code": self.product.sku, "qty": D("2"),
                                         "unit_price": D("100")}])
        sale, _, _ = services.convert_to_sale(q.pk, u, self.gsby)
        self.assertEqual((sale.currency, sale.tax_enabled), ("USD", True))
        self.assertEqual(sale.total, D("218.00"))                           # 200 + GST 9%
        self.assertEqual(round(sale.sgd_rate, 4), round(D("1.52") / D("1.15"), 4))
        self.assertEqual(sale.total_sgd, to_sgd(D("218.00"), "USD", sale.sgd_rate))
        self.assertTrue(sale.currency_fixed)
        # overseas tanpa GST
        q2, _ = services.save_quotation(u, self.header(currency="EUR", gst_on=False),
                                        [{"product": self.product, "type_code": self.product.sku, "qty": D("1"),
                                          "unit_price": D("100")}])
        s2, _, _ = services.convert_to_sale(q2.pk, u, self.gsby)
        self.assertEqual((s2.currency, s2.tax_enabled, s2.total, s2.sgd_rate), ("EUR", False, D("100.00"), D("1.52")))

    def post(self, **kw):
        d = {"desk": "1", "token": str(uuid.uuid4()), "number": "", "number_auto": "", "date": "2026-12-10",
             "customer": self.customer.pk, "customer_name": "Contoh Pte Ltd", "address": "1 Jalan Contoh\nSingapore 123456",
             "attn": "Ms Lee", "email": "lee@example.com", "phone": "", "customer_ref": "RFQ-77",
             "gst_on": "1", "currency": "SGD", "payment_term": "30 Days", "incoterms": "DAP Singapore",
             "validity_days": "30", "margin_percent": "20", "discount_percent": "", "prepared_by": "Indoor Sales",
             "remarks": "Partial shipment allowed.", "eur_rate": "1.52", "usd_rate": "1.15",
             "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0",
             "lines-MAX_NUM_FORMS": "1000",
             "lines-0-type_code": "PL-EUR-1", "lines-0-description": "Switch", "lines-0-qty": "3", "lines-0-uom": "PC",
             "lines-0-unit_price": "", "lines-0-list_price": "100", "lines-0-list_currency": "EUR",
             "lines-0-stock_note": "7-8 working days",
             "lines-1-type_code": "CUSTOM-1", "lines-1-description": "Engineering", "lines-1-qty": "1", "lines-1-uom": "PC",
             "lines-1-unit_price": "500", "lines-1-stock_note": ""}
        d.update(kw)
        return d

    def test_form_page_and_post(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_create"))
        for text in ("Commercial terms", "Part numbers", "Default rates", 'name="margin_percent"', 'name="usd_rate"',
                     "Overseas", 'name="desk"'):
            self.assertContains(r, text)
        r = self.client.post(reverse("quotation_create"), self.post())
        q = Quotation.objects.get()
        self.assertRedirects(r, reverse("quotation_detail", args=[q.pk]))
        self.assertEqual((q.currency, q.gst_on, q.margin_percent, q.validity_days, q.customer_ref, q.prepared_by),
                         ("SGD", True, D("20"), 30, "RFQ-77", "Indoor Sales"))
        self.assertEqual(list(q.lines.values_list("unit_price", flat=True)), [D("190.00"), D("500.00")])
        self.assertEqual(q.validity, "30 days")
        self.assertTrue(q.intro and q.subject and q.signer_name)          # isian surat lama terisi bawaan
        # halaman dokumen: tata letak baru
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        for text in ("QUOTATION", "Quotation for", "Commercial terms", "Payment Terms", "DAP Singapore", "RFQ-77",
                     "Valid Until", "09 Jan 2027", "Unit Price (SGD)", "GST 9% (SGD)", "GRAND TOTAL (SGD)", "1,166.30",
                     "Partial shipment allowed.", "Warranty: 12 months", "1 Jalan Contoh"):
            self.assertContains(r, text)
        # ubah: ganti ke USD tanpa GST → harga otomatis dihitung ulang, harga manual tetap
        r = self.client.get(reverse("quotation_form", args=[q.pk]))
        self.assertContains(r, 'value="RFQ-77"')
        edit = self.post(currency="USD", gst_on="0", **{"lines-INITIAL_FORMS": "2"})
        r = self.client.post(reverse("quotation_form", args=[q.pk]), edit)
        self.assertEqual(r.status_code, 302)
        q.refresh_from_db()
        self.assertEqual((q.currency, q.gst_on), ("USD", False))
        self.assertEqual(list(q.lines.values_list("unit_price", flat=True)), [D("143.75"), D("500.00")])
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, "GRAND TOTAL (USD)")
        self.assertNotContains(r, "GST 9%")

    def test_item_outside_price_list_needs_a_price(self):
        self.client.login(username="sales", password=PASSWORD)
        bad = self.post(**{"lines-1-unit_price": ""})
        r = self.client.post(reverse("quotation_create"), bad)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "CUSTOM-1")
        self.assertFalse(Quotation.objects.exists())

    def test_save_default_rates(self):
        url = reverse("quotation_save_rates")
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.post(url, {"eur_rate": "1.6", "usd_rate": "1.2"}).status_code, 403)
        self.client.login(username="owner", password=PASSWORD)
        self.assertEqual(self.client.post(url, {"eur_rate": "0", "usd_rate": "1.2"}).status_code, 400)
        r = self.client.post(url, {"eur_rate": "1.6", "usd_rate": "1.2"})
        self.assertEqual(r.json(), {"ok": True})
        co = CompanySetting.get()
        self.assertEqual((co.eur_rate, co.usd_rate), (D("1.6000"), D("1.2000")))
