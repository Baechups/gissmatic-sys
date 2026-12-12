"""Tarik data penawaran sesuai filter daftar → Excel / PDF, dikelompokkan per hari."""
import datetime as dt
import io
import sys
import types
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from core.tests_base import PASSWORD, Fixtures

from . import services
from . import tests as qt


class QuotationExportTests(Fixtures, TestCase):
    header = qt.QuotationTests.header      # helper saja (bukan subclass, agar tes penawaran tidak terulang)
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def make(self, day, price, name="PT A"):
        q, _ = services.save_quotation(self.users["sales"], self.header(date=dt.date(2026, 10, day), customer_name=name),
                                       [self.line(unit_price=Decimal(price))])
        return q

    def test_excel_grouped_per_day_with_filters(self):
        self.make(27, "1000", "PT Satu")
        self.make(28, "2000", "PT Dua")
        self.make(28, "3000", "PT Tiga")
        self.make(20, "9999", "PT Lama")      # di luar rentang tanggal
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_list"), {"date_from": "2026-10-27", "date_to": "2026-10-28", "export": "xlsx"})
        self.assertIn("spreadsheet", r["Content-Type"])
        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        vals = [[c for c in row] for row in ws.iter_rows(values_only=True)]
        flat = " | ".join(str(c) for row in vals for c in row if c is not None)
        self.assertIn("27 October 2026 – 28 October 2026", vals[0][0])
        self.assertIn("Wednesday, 28 October 2026", flat)
        self.assertIn("Tuesday, 27 October 2026", flat)
        self.assertNotIn("PT Lama", flat)
        self.assertIn("3 penawaran", vals[2][0])
        day28 = next(row for row in vals if row[0] == "Wednesday, 28 October 2026")
        self.assertEqual(day28[7], 5000)
        total = next(row for row in vals if row[0] == "TOTAL (S$)")
        self.assertEqual(total[7], 6000)
        # daftar biasa tetap tampil normal + tombol export
        self.assertContains(self.client.get(reverse("quotation_list")), 'value="pdf"')

    def test_pdf_uses_same_filters(self):
        self.make(28, "2000", "PT Dua")
        self.client.login(username="sales", password=PASSWORD)
        seen = {}

        class FakeHTML:
            def __init__(self, string, base_url=None):
                seen["html"] = string

            def write_pdf(self):
                return b"%PDF-fake"
        with mock.patch.dict(sys.modules, {"weasyprint": types.SimpleNamespace(HTML=FakeHTML)}):
            r = self.client.get(reverse("quotation_list"), {"status": "draft", "export": "pdf"})
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertIn("PT Dua", seen["html"])
        self.assertIn("Status: <b>Draft</b>", seen["html"])
        self.assertIn("Wednesday, 28 October 2026", seen["html"])
