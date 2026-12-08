"""Termin pembayaran penjualan barang (v1.10.60): DP / pelunasan, invoice per termin, faktur Excel, peringatan CBD."""
import datetime as dt
import io
from decimal import Decimal

import openpyxl
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures

from . import project, services, terms
from .models import Sale

DP_CBD = [{"label": "PEMBAYARAN UANG MUKA 30%", "percent": Decimal("30"), "condition": terms.AFTER_PO, "due_days": 0},
          {"label": "PELUNASAN 70%", "percent": Decimal("70"), "condition": terms.CBD, "due_days": 0}]


class SaleTermTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        from core.models import CompanySetting
        co = CompanySetting.get()
        co.tax_rate = Decimal("11")
        co.save()

    def header(self, tax=True):
        return {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby,
                "tax_enabled": tax, "customer_po": "PO-2607-0005", "notes": ""}

    def lines(self):
        return [{"product": self.product, "qty": Decimal("2"), "unit_price": Decimal("1000000"), "discount_percent": 0}]

    def sale(self, tax=True, confirm=True):
        s, _ = services.save_draft(self.users["sales"], self.header(tax), self.lines(), terms=DP_CBD)
        if confirm:
            s, _ = services.confirm_sale(s.pk, self.users["sales"])
        return s

    def test_plan_invoice_payment_and_faktur(self):
        s = self.sale()
        t1, t2 = s.terms.all()
        self.assertEqual((t1.dpp, t2.dpp), (Decimal("600000"), Decimal("1400000")))
        self.assertEqual(t1.tax_amount + t2.tax_amount, s.tax_amount)
        self.assertEqual(t1.total + t2.total, s.total)
        with self.assertRaises(BusinessError):                         # bertermin: tanpa invoice biasa
            from invoicing.services import create_invoice
            create_invoice(s.pk, self.users["admin"], timezone.localdate())

        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(r, "PEMBAYARAN UANG MUKA 30%")
        self.assertNotContains(r, reverse("invoice_create", args=[s.pk]))
        r = self.client.post(reverse("ptx_term_invoice", args=[t1.pk]), {
            "invoice_date": timezone.localdate().isoformat(), "due_days": "0", "faktur_number": "GIS26.08SG-000065",
            "tax_enabled": "1", "tax_rate": "11"})
        t1.refresh_from_db()
        self.assertRedirects(r, reverse("ptx_term_doc", args=[t1.pk]), fetch_redirect_response=False)
        self.assertTrue(t1.is_invoiced)
        self.assertEqual(t1.faktur_number, "GIS26.08SG-000065")

        ws = openpyxl.load_workbook(io.BytesIO(self.client.get(reverse("ptx_term_xlsx", args=[t1.pk])).content)).active
        self.assertEqual(ws["L2"].value, "GIS26.08SG-000065")
        self.assertEqual(ws["L3"].value, "-")                          # belum ada surat jalan
        self.assertEqual(ws["E6"].value, "CASH")
        self.assertEqual(ws["E9"].value, "PLC-1")                      # barang tetap tercantum
        self.assertEqual(ws["E10"].value, "PEMBAYARAN UANG MUKA 30%")
        self.assertEqual((ws["N10"].value, ws["N20"].value), (600000, 600000))

        # CBD belum lunas → surat jalan hanya diberi peringatan
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertContains(r, "PELUNASAN 70%")
        self.assertContains(r, "belum lunas")
        services.add_payment(s.pk, self.users["admin"], timezone.localdate(), s.total, "transfer", "", "", None)
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertNotContains(r, "belum lunas")
        self.assertEqual(terms.payment_text(t2), "CBD")

    def test_ppn_set_at_first_term_invoice(self):
        s = self.sale(tax=False)
        t1, t2 = s.terms.all()
        self.assertEqual(t1.tax_amount, 0)
        project.invoice_term(t1.pk, self.users["admin"], timezone.localdate(), tax_enabled=True, tax_rate=Decimal("11"))
        s.refresh_from_db()
        t1.refresh_from_db(); t2.refresh_from_db()
        self.assertTrue(s.tax_enabled)
        self.assertEqual((t1.tax_amount, t2.tax_amount), (Decimal("66000"), Decimal("154000")))
        self.assertEqual(t1.total + t2.total, s.total)
        with self.assertRaises(BusinessError):                         # GST terkunci setelah termin pertama ditagih
            project.invoice_term(t2.pk, self.users["admin"], timezone.localdate(), tax_enabled=False)

    def test_term_invoice_in_list_and_edit(self):
        """v1.10.62: invoice termin tampil di menu Invoice dan bisa diubah (nomor, tanggal, tempo, no. faktur)."""
        s = self.sale()
        t1, t2 = s.terms.all()
        today = timezone.localdate()
        project.invoice_term(t1.pk, self.users["admin"], today, faktur_number="F-1")
        project.invoice_term(t2.pk, self.users["admin"], today)
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("invoice_list"))
        t1.refresh_from_db()
        self.assertContains(r, t1.number)
        self.assertContains(r, reverse("ptx_term_xlsx", args=[t1.pk]))
        services.add_payment(s.pk, self.users["admin"], today, t1.total, "transfer", "", "", None)
        r = self.client.get(reverse("invoice_list") + "?status=paid")
        self.assertContains(r, t1.number)
        self.assertNotContains(r, reverse("ptx_term_doc", args=[t2.pk]))

        self.assertContains(self.client.get(reverse("ptx_term_doc", args=[t1.pk])), reverse("ptx_term_edit", args=[t1.pk]))
        t2.refresh_from_db()
        r = self.client.post(reverse("ptx_term_edit", args=[t1.pk]), {     # nomor bentrok dengan termin lain
            "number": t2.number, "invoice_date": today.isoformat(), "due_days": "0"})
        self.assertContains(r, "sudah dipakai")
        r = self.client.post(reverse("ptx_term_edit", args=[t1.pk]), {
            "number": "INV-DP-01", "invoice_date": today.isoformat(), "due_days": "14", "faktur_number": "F-2",
            "notes": "DP"})
        self.assertRedirects(r, reverse("ptx_term_doc", args=[t1.pk]), fetch_redirect_response=False)
        t1.refresh_from_db()
        self.assertEqual((t1.number, t1.faktur_number, t1.due_days, t1.invoice_notes), ("INV-DP-01", "F-2", 14, "DP"))
        self.assertEqual(t1.due_date, today + dt.timedelta(days=14))
        self.assertEqual(t1.dpp, Decimal("600000"))

    def test_form_terms_copy_and_normal(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"))
        self.assertContains(r, "50% DP + 50% CBD")
        s = self.sale(confirm=False)
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertContains(r, "PELUNASAN 70%")
        services.save_draft(self.users["sales"], self.header(), self.lines(), sale=s, terms=[])     # normal lagi
        self.assertFalse(s.terms.exists())
        with self.assertRaises(BusinessError):
            services.save_draft(self.users["sales"], self.header(), self.lines(), sale=s,
                                terms=[dict(DP_CBD[0], percent=Decimal("40")), DP_CBD[1]])
        s = self.sale()
        services.cancel_sale(s.pk, self.users["sales"], "Salah input harga")
        new = services.copy_to_draft(s.pk, self.users["sales"])
        self.assertEqual(list(new.terms.values_list("label", "percent")),
                         [("PEMBAYARAN UANG MUKA 30%", Decimal("30")), ("PELUNASAN 70%", Decimal("70"))])
        self.assertEqual(Sale.objects.get(pk=new.pk).status, Sale.DRAFT)
