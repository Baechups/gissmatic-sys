"""v1.9.95: export e-Faktur Coretax (XML impor Faktur Keluaran) + NPWP/NITKU pelanggan."""
import xml.etree.ElementTree as ET
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import CompanySetting
from core.tests_base import PASSWORD
from sales import services as ssv
from sales.tests import SaleMixin

from . import coretax
from .services import create_invoice


class CoretaxTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        co = CompanySetting.get()
        co.npwp = "01.234.567.8-901.000"
        co.save()

    def invoice(self, tax=True, npwp="0013345678901000", qty="2"):
        self.customer.npwp = npwp
        self.customer.save()
        s = self.make_sale(qty=qty)
        ssv.confirm_sale(s.pk, self.users["sales"])
        today = timezone.localdate()
        return create_invoice(s.pk, self.users["admin"], today, due_date=today, tax_enabled=tax,
                              tax_rate=Decimal("11") if tax else None, number=f"INV/CT/{s.pk}")[0]

    def test_tin_and_idtku(self):
        self.assertEqual(coretax.tin("01.234.567.8-901.000"), "0012345678901000")
        self.assertEqual(coretax.tin("0012345678901000"), "0012345678901000")
        self.assertEqual(coretax.tin("123"), "")
        self.assertEqual(coretax.idtku("0012345678901000"), "0012345678901000000000")
        self.assertEqual(coretax.idtku("0012345678901000", "0012345678901000000001"), "0012345678901000000001")

    def test_xml_values_dpp_nilai_lain(self):
        inv = self.invoice()
        root = ET.fromstring(coretax.build_xml([inv]))
        self.assertEqual(root.findtext("TIN"), "0012345678901000")
        t = root.find("ListOfTaxInvoice/TaxInvoice")
        self.assertEqual((t.findtext("TrxCode"), t.findtext("RefDesc"), t.findtext("BuyerTin")),
                         ("04", inv.number, "0013345678901000"))
        self.assertEqual(t.findtext("SellerIDTKU"), "0012345678901000000000")
        g = t.find("ListOfGoodService/GoodService")
        self.assertEqual((g.findtext("Opt"), g.findtext("Qty"), g.findtext("TaxBase")), ("A", "2", "2000000"))
        self.assertEqual((g.findtext("OtherTaxBase"), g.findtext("VATRate"), g.findtext("VAT")),
                         ("1833333.33", "12", "220000"))           # 11/12 × DPP × 12% = 11% DPP
        inv.sale.refresh_from_db()
        self.assertEqual(inv.sale.tax_amount, Decimal("220000"))

    def test_problems_and_page(self):
        ok = self.invoice()
        no_tax = self.invoice(tax=False)
        self.assertEqual(coretax.problems(ok), [])
        self.customer.npwp = ""
        self.customer.save()
        ok.sale.customer.refresh_from_db()
        self.assertIn("NPWP pelanggan kosong / tidak 15–16 digit", coretax.problems(ok))
        self.customer.npwp = "0013345678901000"
        self.customer.save()
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("invoice_coretax"))
        self.assertEqual(r.context["n_ok"], 1)                   # invoice tanpa PPN tidak ikut
        self.assertNotContains(r, no_tax.number)
        x = self.client.get(reverse("invoice_coretax"), {"download": "1"})
        self.assertEqual(x["Content-Type"], "application/xml")
        self.assertIn(ok.number.encode(), x.content)
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("invoice_coretax")).status_code, 403)

    def test_customer_npwp_validation(self):
        self.client.login(username="admin", password=PASSWORD)
        data = {"name": "PT Pajak", "phone": "031-111111", "address": "Sby", "is_active": "on", "npwp": "12345",
                "contacts-TOTAL_FORMS": "0", "contacts-INITIAL_FORMS": "0", "contacts-MIN_NUM_FORMS": "0",
                "contacts-MAX_NUM_FORMS": "1000"}
        r = self.client.post(reverse("customer_create"), data)
        self.assertContains(r, "NPWP harus 15 atau 16 digit")
        data["npwp"] = "01.234.567.8-901.000"
        self.assertEqual(self.client.post(reverse("customer_create"), data).status_code, 302)
