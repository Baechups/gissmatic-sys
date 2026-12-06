import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from core.tests_base import PASSWORD, Fixtures

from . import customer_import as ci
from .models import Customer

HEAD = ["Pelanggan", "Nama di surat", "Attn", "CC", "Kota pelanggan", "Telp", "Email", "Email lain", "Termin (hari)"]


def xlsx(rows, head=HEAD):
    wb = Workbook()
    ws = wb.active
    ws.append(head)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile("pelanggan.xlsx", buf.getvalue(),
                              content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class CustomerImportTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def rows(self):
        return [
            ["PT. BINA INDONESIA", "PT. BINA INDONESIA", "Bpk. Andi Hadi", "", "SURABAYA", "031-5550 106",
             "andi@example.com", "", 30],
            ["PT Pelanggan", "PT. PELANGGAN", "Ibu Titik", "", "SIDOARJO", "031-999", "bukan-email", "", "45"],
            ["PT. BINA INDONESIA", "dobel", "", "", "", "", "", "", ""],
        ]

    def test_new_and_fill_blank_only(self):
        rows = ci.read_rows(xlsx(self.rows()))
        plan = {p["name"]: p for p in ci.plan(rows)}
        self.assertEqual(len(plan), 2)   # baris dobel diabaikan
        self.assertEqual(plan["PT. BINA INDONESIA"]["action"], "baru")
        p = plan["PT Pelanggan"]
        self.assertEqual(p["action"], "ubah")
        self.assertNotIn("phone", p["changes"])   # telepon sudah terisi → tidak ditimpa
        self.assertNotIn("email", p["changes"])   # email tidak valid → dibuang
        created, updated, n_contacts = ci.apply(rows, self.users["admin"])
        self.assertEqual((created, updated, n_contacts), (1, 1, 2))
        bina = Customer.objects.get(name="PT. BINA INDONESIA")
        self.assertEqual((bina.city, bina.contact_person, bina.payment_terms_days), ("SURABAYA", "Bpk. Andi Hadi", 30))
        self.assertEqual(bina.address, "SURABAYA")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.phone, "031-123456")
        self.assertEqual((self.customer.letter_name, self.customer.city, self.customer.payment_terms_days),
                         ("PT. PELANGGAN", "SIDOARJO", 45))
        # impor ulang → tidak ada yang berubah
        self.assertEqual(ci.apply(rows, self.users["admin"]), (0, 0, 0))

    def test_overwrite(self):
        rows = ci.read_rows(xlsx(self.rows()))
        ci.apply(rows, self.users["admin"], overwrite=True)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.phone, "031-999")

    def test_missing_name_column(self):
        from core.exceptions import BusinessError
        with self.assertRaises(BusinessError):
            ci.read_rows(xlsx([["x"]], head=["Nama"]))

    def test_view_preview_then_confirm(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("customer_import"), {"file": xlsx(self.rows())})
        self.assertContains(r, "1 baru")
        self.assertContains(r, "1 diperbarui")
        self.assertEqual(Customer.objects.count(), 1)   # pratinjau belum menyimpan
        token = r.context["token"]
        r = self.client.post(reverse("customer_import"), {"confirm": token})
        self.assertRedirects(r, reverse("customer_list"))
        self.assertEqual(Customer.objects.count(), 2)
        self.assertContains(self.client.get(reverse("customer_list")), "SURABAYA")

    def test_gudang_cannot_import(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("customer_import")).status_code, 403)

    def test_quotation_form_uses_letter_name_and_city(self):
        from quotations.views import _customer_info
        self.customer.letter_name, self.customer.city = "PT. PELANGGAN", "SIDOARJO"
        self.customer.save()
        info = _customer_info()[str(self.customer.pk)]
        self.assertEqual(info["name"], "PT. PELANGGAN")
        self.assertEqual(info["terms"]["location"], "SIDOARJO")
