"""Nomor invoice diketik user (format bebas per cabang); usulan dari nomor terakhir cabang yang sama."""
import datetime as dt

from django.test import TestCase
from django.urls import reverse

from core.models import Branch
from core.tests_base import PASSWORD
from sales import services as sales_services
from sales.tests import SaleMixin

from .models import Invoice
from .services import create_invoice, suggest_number


class InvoiceNumberTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")

    def confirmed(self, branch=None):
        s = self.make_sale(qty="1", disc="0", date=dt.date(2026, 10, 1))
        if branch:
            s.branch = branch
            s.save(update_fields=["branch"])
        sales_services.confirm_sale(s.pk, self.users["sales"])
        return s

    def post(self, s, number):
        return self.client.post(reverse("invoice_create", args=[s.pk]), {
            "number": number, "invoice_date": "2026-10-05", "terms_days": "30", "due_date": "2026-11-04",
            "tax_enabled": "", "tax_rate": "", "bank_info": "", "payment_notes": "", "notes": ""})

    def test_manual_number_unique_and_suggestion_per_branch(self):
        self.client.login(username="admin", password=PASSWORD)
        s1 = self.confirmed(self.sby)
        r = self.client.get(reverse("invoice_create", args=[s1.pk]))
        self.assertEqual(r.context["form"]["number"].value(), "")          # belum ada invoice SBY → kosong
        self.assertRedirects(self.post(s1, "  INV/SBY/0156/X/26 "), reverse("invoice_detail", args=[Invoice.objects.get().pk]),
                             fetch_redirect_response=False)
        self.assertEqual(Invoice.objects.get().number, "INV/SBY/0156/X/26")
        # usulan berikutnya untuk SBY: angka urut +1 dengan nol di depan
        s2 = self.confirmed(self.sby)
        self.assertEqual(suggest_number(s2), "INV/SBY/0157/X/26")
        self.assertEqual(self.client.get(reverse("invoice_create", args=[s2.pk])).context["form"]["number"].value(),
                         "INV/SBY/0157/X/26")
        # nomor dobel ditolak (tanpa beda huruf besar/kecil)
        r = self.post(s2, "inv/sby/0156/x/26")
        self.assertContains(r, "sudah dipakai")
        self.assertEqual(Invoice.objects.count(), 1)
        # cabang lain punya format & urutan sendiri
        s3 = self.confirmed(self.jkt)
        self.assertEqual(suggest_number(s3), "")
        self.post(s3, "GIS-JKT/2026/0042")
        s4 = self.confirmed(self.jkt)
        self.assertEqual(suggest_number(s4), "GIS-JKT/2026/0043")
        self.assertEqual(suggest_number(s2), "INV/SBY/0157/X/26")
        # wajib diisi
        r = self.post(s2, "")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Invoice.objects.filter(sale=s2).count(), 0)

    def test_service_without_number_still_auto(self):
        s = self.confirmed()
        inv, _ = create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5))
        self.assertTrue(inv.number.startswith("INV-"))
