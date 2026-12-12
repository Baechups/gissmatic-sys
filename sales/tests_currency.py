"""Mata uang dokumen: pelanggan lokal = SGD, pelanggan overseas = EUR (penawaran, penjualan, invoice, pembayaran).
Laporan gabungan dikonversi ke S$ memakai kurs dokumen."""
import datetime as dt
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.money import format_money, fx, terbilang, to_sgd
from core.tests_base import PASSWORD

from . import receivables as ar
from . import services
from .forms import CustomerForm
from .models import Customer
from .reports import build_report
from .tests import SaleMixin


class MoneyHelperTests(TestCase):
    def test_symbols_and_words(self):
        self.assertEqual(format_money(D("1234.5")), "S$ 1,234.50")
        self.assertEqual(format_money(D("1234.5"), currency="EUR"), "€ 1,234.50")
        self.assertEqual(format_money(D("1234.5"), prefix=""), "1,234.50")
        self.assertEqual(terbilang(D("2.50")), "Two Singapore dollars and fifty cents")
        self.assertEqual(terbilang(D("1"), "EUR"), "One euro")
        self.assertEqual(terbilang(D("1250.01"), "EUR"), "One thousand two hundred fifty euros and one cent")

    def test_fx_and_to_sgd(self):
        self.assertEqual(fx("EUR", "SGD", D("1.45")), D("1.45"))
        self.assertEqual(fx("EUR", "EUR", D("1.45")), 1)
        self.assertEqual(fx("SGD", "SGD", None), 1)
        self.assertEqual(round(fx("SGD", "EUR", D("1.25")), 4), D("0.8000"))
        self.assertEqual(fx("SGD", "EUR", None), 0)
        self.assertEqual(to_sgd(D("100"), "EUR", D("1.45")), D("145.00"))
        self.assertEqual(to_sgd(D("100"), "SGD", None), D("100"))


class DocumentCurrencyTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.overseas = Customer.objects.create(name="Kunde GmbH", phone="-", address="Hamburg",
                                               market=Customer.OVERSEAS)

    def eur_sale(self, price="100", qty="2", rate=None, tax=False):
        header = {"date": timezone.localdate(), "customer": self.overseas, "warehouse": self.gsby,
                  "tax_enabled": tax, "customer_po": "", "notes": ""}
        if rate:
            header["eur_rate"] = D(rate)
        lines = [{"product": self.product, "qty": D(qty), "unit_price": D(price), "discount_percent": D("0")}]
        return services.save_draft(self.users["sales"], header, lines)[0]

    def test_customer_currency(self):
        self.assertEqual(self.customer.market, Customer.LOCAL)
        self.assertEqual(self.customer.currency, "SGD")
        self.assertEqual(self.overseas.currency, "EUR")

    def test_sale_takes_customer_currency_and_rate(self):
        local = self.make_sale()
        self.assertEqual(local.currency, "SGD")
        s = self.eur_sale()
        self.assertEqual((s.currency, s.total), ("EUR", D("200.00")))
        self.assertEqual(s.eur_rate, D("1.45"))              # tanpa kurs di form → kurs perusahaan
        self.assertEqual(s.total_sgd, D("290.00"))
        self.assertEqual(self.eur_sale(rate="1.5").eur_rate, D("1.5"))

    def test_reports_are_converted_to_sgd(self):
        today = timezone.localdate()
        local = self.make_sale(qty="1", price="1000")
        eur = self.eur_sale(price="100", qty="2", rate="1.5")              # € 200 = S$ 300
        for s in (local, eur):
            services.confirm_sale(s.pk, self.users["sales"])
        r = build_report(today, today)
        self.assertEqual(r["total_sales"], D("1300.00"))
        services.add_payment(eur.pk, self.users["sales"], today, D("50"), "transfer")     # € 50 = S$ 75
        r = build_report(today, today)
        self.assertEqual(r["payments_received"], D("75.00"))
        self.assertEqual(r["receivable_all"], D("1225.00"))

    def test_receivables_per_customer_and_combined(self):
        eur = self.eur_sale(price="100", qty="2", rate="1.5")
        services.confirm_sale(eur.pk, self.users["sales"])
        rows = ar.items()
        self.assertEqual(rows[0]["balance"], D("200.00"))                  # mata uang penjualan
        self.assertEqual(rows[0]["balance_sgd"], D("300.00"))
        self.assertEqual(ar.summarize(rows)["total"], D("300.00"))         # gabungan → S$
        _, tot = ar.statement(self.overseas, type(eur).objects.items())
        self.assertEqual(tot["total"], D("200.00"))                        # kartu pelanggan → € pelanggan itu

    def test_pages_show_euro(self):
        s = self.eur_sale()
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(r, "€ 200.00")
        self.assertNotContains(r, "S$ 200.00")
        r = self.client.get(reverse("sale_list"))
        self.assertContains(r, "€ 200.00")
        r = self.client.get(reverse("sale_detail", args=[self.make_sale().pk]))
        self.assertNotContains(r, "€")

    def test_market_locked_after_documents(self):
        self.eur_sale()
        data = {"name": self.overseas.name, "market": Customer.LOCAL, "phone": "-", "address": "Hamburg",
                "is_active": "on"}
        f = CustomerForm(data, instance=self.overseas)
        self.assertFalse(f.is_valid())
        self.assertIn("market", f.errors)
        fresh = Customer.objects.create(name="Baru", phone="-", address="-")
        f = CustomerForm({**data, "name": "Baru", "market": Customer.OVERSEAS}, instance=fresh)
        self.assertTrue(f.is_valid(), f.errors)


class QuotationCurrencyTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.overseas = Customer.objects.create(name="Kunde GmbH", phone="-", address="Hamburg",
                                               market=Customer.OVERSEAS)

    def test_project_base_price_converted_to_document_currency(self):
        from quotations.project import price_lines
        lines = [{"section": "material", "list_price": D("100"), "list_currency": "EUR", "price_level": 0,
                  "price_factor": D("1.2")},
                 {"section": "material", "list_price": D("145"), "list_currency": "SGD", "price_level": 0,
                  "price_factor": D("1")}]
        local = price_lines({"customer": self.customer, "eur_rate": D("1.45")}, lines)
        self.assertEqual([l["unit_price"] for l in local], [D("174.00"), D("145.00")])
        eur = price_lines({"customer": self.overseas, "eur_rate": D("1.45")}, lines)
        self.assertEqual([l["unit_price"] for l in eur], [D("120.00"), D("100.00")])
