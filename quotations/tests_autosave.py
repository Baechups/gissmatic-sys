"""Draft otomatis penawaran baru: tersimpan tanpa nomor, bisa dilanjutkan/dibuang, hilang setelah disimpan."""
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core.tests_base import PASSWORD, Fixtures

from .models import Quotation, QuotationAutosave


class AutosaveTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.other = User.objects.create_user(username="sales2", password=PASSWORD, branch=cls.sby)
        cls.other.groups.add(Group.objects.get(name="sales"))

    def form_data(self, **kw):
        d = {"number": "", "number_auto": "", "date": "2026-10-28", "customer": self.customer.pk,
             "customer_name": "", "attn": "Ibu Intan", "location": "", "phone": "", "email": "",
             "lamp": "-", "subject": "Quotation", "brand": "SIEMENS", "intro": "x", "price_term": "", "payment_term": "",
             "payment_note": "", "delivery_term": "", "extra_terms": "", "validity": "3 (tiga) hari.", "closing": "",
             "city": "Surabaya", "signer_name": "Sales", "signer_title": "", "sales_code": "", "token": "",
             "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0",
             "lines-MAX_NUM_FORMS": "1000", "lines-0-type_code": "PLC-1", "lines-0-product": "",
             "lines-0-description": "PLC", "lines-0-qty": "2", "lines-0-uom": "PC", "lines-0-unit_price": "1000",
             "lines-0-stock_note": ""}
        d.update(kw)
        return d

    def test_autosave_restore_and_finish(self):
        self.client.login(username="sales", password=PASSWORD)
        url = reverse("quotation_autosave")
        # isian kosong → tidak disimpan
        r = self.client.post(url, {"kind": "item", "customer": "", "lines-0-type_code": "", "lines-0-uom": "PC"})
        self.assertIsNone(r.json()["id"])
        r = self.client.post(url, {"kind": "item", **self.form_data()})
        aid = r.json()["id"]
        a = QuotationAutosave.objects.get(pk=aid)
        self.assertEqual((a.customer_name, a.attn, a.n_lines), ("PT Pelanggan", "Ibu Intan", 1))
        self.assertEqual(Quotation.objects.count(), 0)   # belum memakai nomor QTT
        # perubahan berikutnya memperbarui draft yang sama
        r = self.client.post(url, {"kind": "item", "autosave_id": aid, **self.form_data(attn="Bpk. Firman")})
        self.assertEqual(r.json()["id"], aid)
        self.assertEqual(QuotationAutosave.objects.get().attn, "Bpk. Firman")

        # muncul di daftar → Lanjutkan membuka form berisi isian tadi
        self.assertContains(self.client.get(reverse("quotation_list")), "belum selesai disimpan")
        r = self.client.get(reverse("quotation_create"), {"autosave": aid})
        self.assertEqual(r.context["header"]["attn"].value(), "Bpk. Firman")
        self.assertEqual(r.context["lines"].forms[0]["type_code"].value(), "PLC-1")
        self.assertEqual(str(r.context["autosave_id"]), str(aid))

        # user lain tidak bisa membuka / membuang draft ini
        self.client.login(username="sales2", password=PASSWORD)
        r = self.client.get(reverse("quotation_create"), {"autosave": aid})
        self.assertEqual(r.context["header"]["attn"].value() or "", "")
        self.client.post(reverse("quotation_autosave_discard", args=[aid]))
        self.assertTrue(QuotationAutosave.objects.filter(pk=aid).exists())

        # disimpan sungguhan → nomor diambil sekarang, draft otomatis hilang
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("quotation_create"), {"autosave_id": aid, **self.form_data(attn="Bpk. Firman")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Quotation.objects.count(), 1)
        self.assertFalse(QuotationAutosave.objects.exists())

    def test_discard(self):
        self.client.login(username="sales", password=PASSWORD)
        aid = self.client.post(reverse("quotation_autosave"), {"kind": "item", **self.form_data()}).json()["id"]
        self.client.post(reverse("quotation_autosave_discard", args=[aid]), {"next": "/penawaran/"})
        self.assertFalse(QuotationAutosave.objects.exists())
        self.assertNotContains(self.client.get(reverse("quotation_list")), "belum selesai disimpan")

    def test_same_page_key_never_duplicates(self):
        """Beacon saat halaman ditinggal bisa terkirim sebelum id draft diterima browser → tetap 1 draft."""
        self.client.login(username="sales", password=PASSWORD)
        url = reverse("quotation_autosave")
        a = self.client.post(url, {"kind": "item", "autosave_key": "k-123", **self.form_data()}).json()["id"]
        b = self.client.post(url, {"kind": "item", "autosave_key": "k-123", **self.form_data(attn="Bpk. Firman")}).json()["id"]
        self.assertEqual(a, b)
        self.assertEqual(QuotationAutosave.objects.count(), 1)
        self.assertEqual(QuotationAutosave.objects.get().attn, "Bpk. Firman")
        # halaman lain (kunci beda) → draft terpisah; user lain dengan kunci sama tidak ikut menimpa
        self.client.post(url, {"kind": "item", "autosave_key": "k-999", **self.form_data()})
        self.client.login(username="sales2", password=PASSWORD)
        self.client.post(url, {"kind": "item", "autosave_key": "k-123", **self.form_data()})
        self.assertEqual(QuotationAutosave.objects.count(), 3)
        self.assertEqual(QuotationAutosave.objects.filter(user__username="sales").count(), 2)
