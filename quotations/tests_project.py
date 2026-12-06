import datetime as dt
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from core.models import CompanySetting
from core.tests_base import PASSWORD, Fixtures
from sales.models import Sale

from . import project, services
from .models import Quotation, QuotationAttachment, QuotationLine


class ProjectQuotationTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.users["sales"].sales_code = "P"
        cls.users["sales"].save()

    def header(self, **kw):
        h = {"date": dt.date(2026, 7, 17), "customer": self.customer, "customer_name": "PT. ALNEKA",
             "attn": "Bpk. Endhy", "cc": "Ibu Lanny", "phone": "031-5550103", "email": "", "location": "SURABAYA",
             "subject": "Penawaran", "intro": project.DEFAULT_INTRO, "closing": project.DEFAULT_CLOSING,
             "city": "Surabaya", "signer_name": "Maria Angelina", "signer_title": "",
             "project_title": "1 Lot Project Drumming VK5", "scope": "Penggantian Batch Controller\nReporting tetap",
             "notes": project.DEFAULT_NOTES, "sf_percent": Decimal("2.5"), "round_to": 100000,
             "eur_rate": Decimal("22000"), "price_level": "7", "price_minus": "0", "price_up": "0",
             "material_price": None, "service_price": None, "print_line_prices": False, **project.DEFAULT_TERMS}
        h.update(kw)
        return h

    def lines(self):
        return [
            {"product": None, "type_code": "6ES7153-2BA02-0XB0", "description": "IM-153", "qty": Decimal("1"),
             "uom": "PC", "brand": "SIEMENS", "section": "material", "stock_note": "INDENT 12-14 WEEKS",
             "list_price": Decimal("700"), "list_currency": "EUR", "price_level": "0", "price_factor": Decimal("1.05")},
            {"product": None, "type_code": "6ES7321-1BL00-0AA0", "description": "DI", "qty": Decimal("1"),
             "uom": "PC", "brand": "SIEMENS", "section": "material", "stock_note": "READY",
             "list_price": Decimal("12425000"), "list_currency": "IDR", "price_level": "0", "price_factor": Decimal("0.77")},
            {"product": None, "type_code": "", "description": "Programming PCS7 for Filling Drum", "qty": Decimal("3"),
             "uom": "day", "brand": "", "section": "service", "stock_note": "",
             "list_price": Decimal("4000000"), "list_currency": "IDR", "price_level": "0", "price_factor": Decimal("1.02")},
        ]

    def make(self, user=None, **kw):
        h, l = project.prepare(self.header(**kw), self.lines())
        q, _ = services.save_quotation(user or self.users["sales"], h, l, sales_code="P")
        return q

    def test_calculation_like_excel(self):
        q = self.make()
        self.assertTrue(q.is_project)
        prices = list(q.lines.values_list("unit_price", flat=True))
        self.assertEqual(prices, [Decimal("16170000"), Decimal("9567250"), Decimal("4080000")])
        self.assertEqual(q.material_cost, Decimal("25737250"))
        self.assertEqual(q.service_cost, Decimal("12240000"))
        # + SF 2,5% lalu dibulatkan ke atas Rp 100.000
        self.assertEqual(q.material_price, Decimal("26400000"))
        self.assertEqual(q.service_price, Decimal("12600000"))
        self.assertEqual(q.subtotal, Decimal("39000000"))
        self.assertTrue(q.number.endswith("/QTT/VII/26/P"))

    def test_level_factor_from_header(self):
        lines = self.lines()[:1]
        lines[0].update(price_level="", price_factor=None)
        h, l = project.prepare(self.header(), lines)
        # P7 default = 0,95^6 → 700 × 22.000 × 0,73509189 = 11.320.415
        self.assertEqual(l[0]["unit_price"], Decimal("11320415"))
        self.assertIsNone(l[0]["price_factor"])

    def test_printed_price_override_kept(self):
        q = self.make(material_price=Decimal("405500000"), service_price=Decimal("60000000"))
        self.assertEqual(q.project_total, Decimal("465500000"))
        self.assertEqual(q.subtotal, Decimal("465500000"))

    def test_shares_qtt_sequence_with_item_quotations(self):
        co = CompanySetting.get(); co.quotation_next_number = 1064; co.save()
        item, _ = services.save_quotation(
            self.users["sales"], {k: v for k, v in self.header().items() if k not in ("material_price", "service_price")},
            [{"product": self.product, "type_code": "PLC-1", "qty": 1, "unit_price": 1000}], sales_code="P")
        q = self.make()
        self.assertEqual(item.number, "1064/QTT/VII/26/P")
        self.assertEqual(q.number, "1065/QTT/VII/26/P")

    def test_revision_keeps_project_data(self):
        q = self.make(material_price=Decimal("30000000"))
        r = services.revise(q.pk, self.users["sales"])
        self.assertTrue(r.number.startswith(f"{q.seq}R1/"))
        self.assertTrue(r.is_project)
        self.assertEqual(r.project_title, q.project_title)
        self.assertEqual(r.material_price, Decimal("30000000"))
        self.assertEqual(list(r.lines.values_list("section", "brand")), list(q.lines.values_list("section", "brand")))

    def test_cannot_convert_to_sale(self):
        q = self.make()
        with self.assertRaises(BusinessError):
            services.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertEqual(Sale.objects.count(), 0)

    def test_lists_are_separate(self):
        q = self.make()
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("project_list")), q.number)
        self.assertNotContains(self.client.get(reverse("quotation_list")), q.number)
        self.assertRedirects(self.client.get(reverse("quotation_detail", args=[q.pk])), reverse("project_detail", args=[q.pk]))
        self.assertRedirects(self.client.get(reverse("quotation_form", args=[q.pk])), reverse("project_form", args=[q.pk]))

    def test_detail_hides_prices_by_default(self):
        q = self.make()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_detail", args=[q.pk]))
        self.assertContains(r, "1 Lot Project Drumming VK5")
        self.assertContains(r, "Rp 26.400.000,-")
        self.assertContains(r, "Scope pekerjaan dalam penawaran ini adalah")
        self.assertNotContains(r, "16,170,000")   # harga per baris tidak dicetak
        q.print_line_prices = True; q.save()
        self.assertContains(self.client.get(reverse("project_detail", args=[q.pk])), "16,170,000")

    def test_form_create_and_edit(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_create"))
        self.assertContains(r, "B. Jasa / Engineering")
        data = {"number": "", "number_auto": "", "date": "2026-07-17", "customer": self.customer.pk,
                "customer_name": "", "attn": "Bpk. Endhy", "cc": "", "location": "SURABAYA", "phone": "", "email": "",
                "subject": "Penawaran", "intro": "Bersama ini", "project_title": "Mirroring PCS7", "scope": "", "notes": "",
                "eur_rate": "22000", "price_level": "7", "price_minus": "0", "price_up": "0",
                "sf_percent": "2.5", "round_to": "100000", "material_price": "", "service_price": "",
                "price_term": "netto", "delivery_term": "", "payment_term": "", "payment_note": "", "extra_terms": "",
                "validity": "3 hari", "closing": "", "city": "Surabaya", "signer_name": "Sales", "signer_title": "",
                "sales_code": "P", "token": "",
                "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-section": "material", "lines-0-type_code": "PLC-1", "lines-0-product": "", "lines-0-description": "PLC",
                "lines-0-qty": "2", "lines-0-uom": "PC", "lines-0-brand": "SIEMENS", "lines-0-list_currency": "IDR",
                "lines-0-list_price": "1000000", "lines-0-price_level": "0", "lines-0-price_factor": "1.2",
                "lines-0-unit_price": "999", "lines-0-stock_note": "READY",
                "lines-1-section": "service", "lines-1-type_code": "", "lines-1-product": "", "lines-1-description": "Commissioning",
                "lines-1-qty": "1", "lines-1-uom": "days", "lines-1-brand": "", "lines-1-list_currency": "IDR",
                "lines-1-list_price": "", "lines-1-price_level": "", "lines-1-price_factor": "",
                "lines-1-unit_price": "5100000", "lines-1-stock_note": ""}
        r = self.client.post(reverse("project_create"), data)
        q = Quotation.objects.get(kind=Quotation.PROJECT)
        self.assertRedirects(r, reverse("project_detail", args=[q.pk]))
        mat = q.lines.get(section=QuotationLine.MATERIAL)
        self.assertEqual(mat.unit_price, Decimal("1200000"))   # dihitung di server, bukan 999 dari browser
        self.assertEqual(mat.product, self.product)
        self.assertEqual(q.service_cost, Decimal("5100000"))
        self.assertEqual(q.material_price, Decimal("2500000"))   # 2.400.000 × 1,025 → 2.460.000 → 2.500.000
        r = self.client.get(reverse("project_form", args=[q.pk]))
        self.assertContains(r, "Commissioning")
        # baris tanpa harga dasar & tanpa @Price ditolak
        data["lines-1-unit_price"] = ""
        r = self.client.post(reverse("project_create"), data)
        self.assertContains(r, "Isi harga dasar atau @Price.")

    def test_excel_and_attachments(self):
        q = self.make()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_xlsx", args=[q.pk]))
        self.assertEqual(r.status_code, 200)
        import io

        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(r.content)).active
        values = [c for row in ws.iter_rows(values_only=True) for c in row if c is not None]
        self.assertIn("IM-153", values)
        self.assertIn("B. JASA / ENGINEERING", values)
        # v1.10.98: kolom Level di kiri FP; terisi hanya untuk baris berharga dasar
        rows = list(ws.iter_rows(values_only=True))
        head = next(r for r in rows if r[0] == "No")
        self.assertEqual(head[6:13], ("Harga dasar", "Mata uang", "Level", "FP", "@Price", "Total", "Stock"))
        items = [r for r in rows if isinstance(r[0], int)]
        self.assertTrue(items)
        priced = [r for r in items if r[6] is not None]
        self.assertTrue(priced, "fixture harus punya baris berharga dasar")
        for r in items:
            self.assertEqual(bool(r[8]), r[6] is not None, r)
            self.assertEqual(r[9] is not None, r[6] is not None, r)
        self.assertRegex(priced[0][8], r"P\d+|Manual")
        self.assertIn("=SUM(L", next(r[11] for r in rows if r[10] == "Jumlah"))

        f = SimpleUploadedFile("penawaran vendor.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        self.client.post(reverse("project_attach_upload", args=[q.pk]), {"files": [f]})
        a = QuotationAttachment.objects.get(quotation=q)
        r = self.client.get(reverse("project_attach_download", args=[q.pk, a.pk]))
        self.assertEqual(r.content, b"%PDF-1.4 test")
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r["Content-Disposition"].startswith("inline"))
        # v1.10.88: tipe dari ekstensi, bukan dari browser — HTML berkedok .pdf tidak pernah disajikan sebagai halaman
        evil = SimpleUploadedFile("jebakan.pdf", b"<script>alert(1)</script>", content_type="text/html")
        self.client.post(reverse("project_attach_upload", args=[q.pk]), {"files": [evil]})
        e = QuotationAttachment.objects.get(quotation=q, name="jebakan.pdf")
        self.assertEqual(e.content_type, "application/pdf")
        QuotationAttachment.objects.filter(pk=e.pk).update(content_type="text/html")     # lampiran lama
        r2 = self.client.get(reverse("project_attach_download", args=[q.pk, e.pk]))
        self.assertEqual(r2["Content-Type"], "application/pdf")
        self.assertEqual(r2["X-Content-Type-Options"], "nosniff")
        xl = SimpleUploadedFile("hitung.xlsx", b"PK", content_type="text/html")
        self.client.post(reverse("project_attach_upload", args=[q.pk]), {"files": [xl]})
        x = QuotationAttachment.objects.get(quotation=q, name="hitung.xlsx")
        r3 = self.client.get(reverse("project_attach_download", args=[q.pk, x.pk]))
        self.assertTrue(r3["Content-Disposition"].startswith("attachment"))
        QuotationAttachment.objects.filter(pk__in=[e.pk, x.pk]).delete()
        bad = SimpleUploadedFile("x.exe", b"MZ", content_type="application/octet-stream")
        self.client.post(reverse("project_attach_upload", args=[q.pk]), {"files": [bad]})
        self.assertEqual(QuotationAttachment.objects.count(), 1)
        self.client.post(reverse("project_attach_delete", args=[q.pk, a.pk]))
        self.assertEqual(QuotationAttachment.objects.count(), 0)

    def test_pdf(self):
        q = self.make()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_pdf", args=[q.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))

    def test_gudang_view_only(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("project_list")).status_code, 200)      # v1.9.87: lihat saja
        self.assertEqual(self.client.get(reverse("project_create")).status_code, 403)
