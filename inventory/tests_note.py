"""v1.10.13: catatan gudang per barang (segel buka, bekas demo…) — diisi gudang, tampil untuk tim penjualan."""
from django.test import TestCase
from django.urls import reverse

from core.models import AuditLog
from core.tests_base import Fixtures


class StockNoteTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def save_note(self, user, text, nxt="/barang/?q=PLC"):
        self.client.force_login(user)
        return self.client.post(reverse("product_note", args=[self.product.pk]), {"stock_note": text, "next": nxt})

    def test_gudang_saves_note_from_list(self):
        r = self.save_note(self.users["gudang"], "  1 pcs   segel buka (SBY) ")
        self.assertRedirects(r, "/barang/?q=PLC", fetch_redirect_response=False)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_note, "1 pcs segel buka (SBY)")
        log = AuditLog.objects.get(action="barang.catatan")
        self.assertEqual(log.data["sesudah"], "1 pcs segel buka (SBY)")
        r = self.client.get(reverse("product_list"))
        self.assertContains(r, "Catatan gudang")
        self.assertContains(r, "1 pcs segel buka (SBY)")
        self.assertContains(r, reverse("product_note", args=[self.product.pk]))
        # kosongkan = hapus catatan
        self.save_note(self.users["gudang"], "")
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_note, "")

    def test_sales_sees_note_but_cannot_edit(self):
        self.product.stock_note = "2 pcs bekas demo (JKT)"
        self.product.save()
        self.assertEqual(self.save_note(self.users["sales"], "coba").status_code, 403)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_note, "2 pcs bekas demo (JKT)")
        self.client.force_login(self.users["sales"])
        res = self.client.get(reverse("product_search"), {"q": "PLC-1"}).json()["results"]
        self.assertEqual(next(x for x in res if x["sku"] == "PLC-1")["note"], "2 pcs bekas demo (JKT)")
        r = self.client.get(reverse("product_list"))
        self.assertContains(r, "2 pcs bekas demo (JKT)")
        self.assertNotContains(r, reverse("product_note", args=[self.product.pk]))

    def test_note_in_product_form(self):
        self.product.stock_note = "Dus penyok"
        self.product.save()
        self.client.force_login(self.users["gudang"])
        r = self.client.get(reverse("product_edit", args=[self.product.pk]))
        self.assertContains(r, 'name="stock_note"')
        self.assertContains(r, "Dus penyok")

    def test_unsafe_next_ignored(self):
        r = self.save_note(self.users["gudang"], "x", nxt="//evil.example/")
        self.assertRedirects(r, reverse("product_list"), fetch_redirect_response=False)
