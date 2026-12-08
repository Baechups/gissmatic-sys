import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD
from sales import services as sales_services
from sales.tests import SaleMixin

from .models import Invoice
from .services import create_invoice


class InvoiceTaxTermsTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def confirmed(self, qty="2", disc="10"):
        s = self.make_sale(qty=qty, disc=disc, date=dt.date(2026, 10, 1))
        sales_services.confirm_sale(s.pk, self.users["sales"])
        return s

    def test_tax_chosen_at_invoice(self):
        s = self.confirmed()  # DPP 1.800.000
        self.assertEqual(s.total, Decimal("1800000"))
        inv, _ = create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), None, "",
                                tax_enabled=True, tax_rate=Decimal("11"), terms_days=45)
        s.refresh_from_db()
        self.assertEqual(s.tax_amount, Decimal("198000"))
        self.assertEqual(s.total, Decimal("1998000"))
        self.assertEqual(inv.due_date, dt.date(2026, 11, 19))

    def test_no_tax_and_rate_required(self):
        s = self.confirmed()
        with self.assertRaises(BusinessError):
            create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), tax_enabled=True, tax_rate=None)
        self.assertFalse(Invoice.objects.exists())
        create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), tax_enabled=False)
        s.refresh_from_db()
        self.assertEqual((s.tax_amount, s.total), (0, Decimal("1800000")))

    def test_tax_cannot_drop_below_paid(self):
        s = self.confirmed()
        sales_services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1800000"), "transfer")
        create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), tax_enabled=True, tax_rate=Decimal("11"))
        s.refresh_from_db()
        self.assertEqual(s.payment_status, "partial")
        self.assertEqual(s.balance_due, Decimal("198000"))

    def test_customer_terms_default_and_save(self):
        self.customer.payment_terms_days = 60
        self.customer.save()
        s = self.confirmed()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("invoice_create", args=[s.pk]))
        self.assertContains(r, 'value="60"')
        self.assertNotContains(r, "Tarif pajak (%)")
        r = self.client.post(reverse("invoice_create", args=[s.pk]), {
            "number": "INV/SBY/0001/X/26", "invoice_date": "2026-10-05", "terms_days": "45", "due_date": "2026-11-19", "save_terms": "on",
            "tax_enabled": "on", "tax_rate": "12", "bank_info": "Bank X 123", "payment_notes": "", "notes": ""})
        self.assertEqual(r.status_code, 302)
        inv = Invoice.objects.get()
        self.assertEqual(inv.due_date, dt.date(2026, 11, 19))
        self.assertEqual(inv.company_snapshot["bank_info"], "Bank X 123")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.payment_terms_days, 45)
        s.refresh_from_db()
        self.assertEqual(s.tax_rate, Decimal("12"))
        page = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(page, "Bank X 123")
        self.assertContains(page, "GST 12%")

    def test_settings_page_has_no_tax_or_terms(self):
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(reverse("company_settings"))
        self.assertNotContains(r, "Tarif pajak")
        self.assertNotContains(r, "Jatuh tempo default")
        r = self.client.get(reverse("sale_create"))
        self.assertNotContains(r, "id_tax_enabled")


class FakturExcelTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def _wb(self, inv):
        import io

        import openpyxl
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("invoice_xlsx", args=[inv.pk]))
        self.assertEqual(r.status_code, 200)
        return openpyxl.load_workbook(io.BytesIO(r.content))

    def test_faktur_shows_discount_as_its_own_row(self):
        """v1.10.101: harga satuan = harga asli, diskon di baris sendiri; total tidak berubah."""
        s = self.make_sale(qty="2", price="1000000", disc="2.5")
        sales_services.confirm_sale(s.pk, self.users["sales"])
        self.deliver(s)
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate(), tax_enabled=True, tax_rate=Decimal("11"))
        ws = self._wb(inv).active
        self.assertEqual((ws["E9"].value, ws["K9"].value, ws["N9"].value), ("PLC-1", 1000000, 2000000))
        self.assertEqual((ws["A10"].value, ws["E10"].value, ws["K10"].value, ws["N10"].value), (None, "DISCOUNT 2.5%", None, -50000))
        self.assertIsNone(ws["E11"].value)
        self.assertEqual((ws["N20"].value, ws["N23"].value), (1950000, float(inv.total)))
        line = s.lines.get()
        line.discount_fixed = True                      # diskon nominal: tanpa persen
        from delivery.sj_excel import discount_row
        self.assertEqual(discount_row(line), ("DISCOUNT", Decimal("-50000")))

    def test_faktur_numbers_and_totals(self):
        s = self.make_sale(qty="2", price="1000000")
        sales_services.confirm_sale(s.pk, self.users["sales"])
        d = self.deliver(s)
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate(), tax_enabled=True, tax_rate=Decimal("11"),
                                terms_days=30)
        s.refresh_from_db()
        ws = self._wb(inv).active
        self.assertEqual(ws["L2"].value, d.number)            # NO faktur = nomor surat jalan
        self.assertEqual(ws["L3"].value, d.number)
        self.assertEqual(ws["E9"].value, "PLC-1")              # cetakan v1.9.84: barang mulai baris 9
        self.assertEqual(ws["A9"].value, 2)
        self.assertEqual(ws["N9"].value, 2000000)
        self.assertEqual(ws["E6"].value, "30 DAYS")            # PAYMENT di kepala
        self.assertEqual(ws["A3"].value, "To")
        self.assertEqual(ws["J22"].value, "GST 11%")
        self.assertEqual(ws["N22"].value, float(s.tax_amount))
        self.assertEqual(ws["N23"].value, float(s.total))
        # alamat panjang tidak dipotong, huruf dikecilkan
        from invoicing.faktur_excel import fit_text
        addr = "Kawasan Industri Contoh Blok E2-1, Kota Contoh, Provinsi Contoh 61385"
        fit_text(ws["E4"], addr)
        self.assertEqual(ws["E4"].value, addr)
        self.assertLess(ws["E4"].font.sz, 11)

    def test_many_lines_split_pages_totals_on_last(self):
        from inventory.models import Product
        from inventory.services import ensure_levels
        lines = []
        for i in range(13):
            p = Product.objects.create(sku=f"X-{i:02d}", name=f"Barang {i}", unit="pcs")
            ensure_levels(p)
            lines.append({"product": p, "qty": Decimal("1"), "unit_price": Decimal("1000"), "discount_percent": Decimal("0")})
        s, _ = sales_services.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                              "warehouse": self.gsby, "customer_po": "", "notes": ""}, lines)
        sales_services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        wb = self._wb(inv)
        self.assertEqual(len(wb.worksheets), 2)
        self.assertEqual(wb.worksheets[0]["N7"].value, "PAGE 1 OF 2")
        self.assertIsNone(wb.worksheets[0]["N23"].value)       # total hanya di halaman terakhir
        self.assertEqual(wb.worksheets[1]["N23"].value, 13000)
        self.assertEqual(wb.worksheets[0]["L2"].value, inv.number)  # belum ada surat jalan → nomor invoice
