"""v1.10.86: Excel kalkulasi penawaran komponen (internal, untuk nego)."""
import datetime as dt
import io
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from core.tests_base import PASSWORD, Fixtures

from . import services
from . import tests as qt


class QuotationCalcExcelTests(Fixtures, TestCase):
    header = qt.QuotationTests.header
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_excel_has_internal_columns_and_formula(self):
        q, _ = services.save_quotation(
            self.users["sales"],
            self.header(date=dt.date(2026, 11, 16), eur_rate=Decimal("19800"), price_level=3, shipping_cost=Decimal("50000")),
            [self.line(type_code="6SL3210-1PE23-3UL0", list_price=Decimal("1712"), list_currency="EUR",
                       unit_price=Decimal("30740000"), ship_per_unit=Decimal("10000")),
             self.line(product=None, type_code="CUSTOM-X", qty=Decimal("2"), unit_price=Decimal("500"), stock_note="")])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_xlsx", args=[q.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn("Kalkulasi", r["Content-Disposition"])
        ws = load_workbook(io.BytesIO(r.content)).active
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        head = rows.index(["No", "Type", "Description", "Qty", "UOM", "Harga dasar", "Mata uang", "Level", "FP",
                           "Ongkir/pc", "@Price", "Total", "Stock"])
        a, b = rows[head + 1], rows[head + 2]
        self.assertEqual(a[1:3], ["6SL3210-1PE23-3UL0", "PLC"])
        self.assertEqual((a[5], a[6], a[7], round(a[8], 4), a[9], a[10]), (1712, "EUR", "P3", 0.9025, 10000, 30740000))
        self.assertEqual(a[11], f"=D{head + 2}*K{head + 2}")           # Total = rumus, ikut berubah saat @Price dinego
        self.assertEqual((b[5], b[7], b[8]), (None, None, None))           # tanpa harga dasar → kolom hitungan kosong
        labels = {row[10]: row[11] for row in rows[head + 3:]}
        self.assertEqual(labels["Ongkos kirim"], 50000)
        self.assertIn("TOTAL", labels)
        self.assertContains(self.client.get(reverse("quotation_detail", args=[q.pk])), reverse("quotation_xlsx", args=[q.pk]))

    def test_branch_scope(self):
        from django.contrib.auth.models import Group

        from accounts.models import User
        from core.models import Branch
        u = User.objects.create_user(username="sales_jkt", password=PASSWORD, branch=Branch.objects.get(code="JKT"))
        u.groups.add(Group.objects.get(name="sales"))
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()])
        self.client.login(username="sales_jkt", password=PASSWORD)
        self.assertIn(self.client.get(reverse("quotation_xlsx", args=[q.pk])).status_code, (403, 404))
