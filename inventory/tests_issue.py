"""Menu Barang Keluar (v1.10.52): daftar stok keluar + Barang Keluar manual (dokumen BK, batal)."""
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures
from sales import services as ss

from . import issues
from . import services as inv
from .models import StockIssue, StockLevel, StockMovement


class StockIssueTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def stock(self, p=None, wh=None):
        return StockLevel.objects.get(product=p or self.product, warehouse=wh or self.gsby).qty

    def post(self, **kw):
        data = {"date": timezone.localdate().isoformat(), "warehouse": self.gsby.pk, "reason": "own_use",
                "notes": "panel demo", "token": "", "sku": ["plc-1", "KBL-1"], "qty": ["3", "10"]}
        data.update(kw)
        return self.client.post(reverse("issue_create"), data)

    def test_form_reduces_stock_list_detail_and_void(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("issue_create")), "Catat barang keluar")
        r = self.post()
        issue = StockIssue.objects.get()
        self.assertRedirects(r, reverse("issue_detail", args=[issue.pk]))
        self.assertTrue(issue.number.startswith("BK-"))
        self.assertEqual((self.stock(), self.stock(self.product2)), (D("7"), D("90")))
        m = StockMovement.objects.get(reference=issue.number, product=self.product)
        self.assertEqual((m.movement_type, m.qty_change, m.reason), (StockMovement.OUT, D("-3"), "Dipakai sendiri · panel demo"))
        r = self.client.get(reverse("issue_list"))
        self.assertContains(r, "Keluar manual")
        self.assertContains(r, reverse("issue_detail", args=[issue.pk]))
        self.assertEqual(r.context["total"], D("13"))
        self.assertContains(self.client.get(reverse("issue_detail", args=[issue.pk])), "Dipakai sendiri")
        self.assertEqual(self.client.get(reverse("issue_list") + "?export=xlsx").status_code, 200)
        self.client.post(reverse("issue_void", args=[issue.pk]), {"reason": "salah input"})
        issue.refresh_from_db()
        self.assertTrue(issue.is_void)
        self.assertEqual((self.stock(), self.stock(self.product2)), (D("10"), D("100")))
        r = self.client.get(reverse("issue_list"))
        self.assertContains(r, "Batal barang keluar")
        self.assertEqual(r.context["total"], D("0"))                       # pembatalan = pengurang
        with self.assertRaises(BusinessError):
            issues.void_issue(issue.pk, self.users["gudang"], "lagi")

    def test_validation_free_stock_reason_and_idempotency(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.post(sku=["TIDAK-ADA"], qty=["1"]), "Barang tidak ditemukan")
        self.assertContains(self.post(reason="other", notes=""), "wajib diberi keterangan")
        self.assertContains(self.post(sku=["PLC-1"], qty=["11"]), "Stok bebas PLC-1")
        # pesanan indent 9 pcs (stok belum dipotong) → stok bebas tinggal 1
        header = {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby, "tax_enabled": False}
        s, _ = ss.save_draft(self.users["sales"], header, [{"product": self.product, "qty": D("9"), "supply": "indent",
                                                            "unit_price": D("1000"), "discount_percent": D("0")}])
        ss.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(issues.free_stock(self.product, self.gsby), D("1"))
        self.assertContains(self.post(sku=["PLC-1"], qty=["2"]), "Stok bebas PLC-1")
        self.assertEqual(StockIssue.objects.count(), 0)
        tok = "0b8e7a52-6c1f-4b8f-9d61-2f3c1a7e4b10"
        self.post(sku=["PLC-1"], qty=["1"], token=tok)
        self.post(sku=["PLC-1"], qty=["1"], token=tok)                       # kirim ulang → tidak dobel
        self.assertEqual((StockIssue.objects.count(), self.stock()), (1, D("9")))
        r = self.client.get(reverse("issue_lookup") + f"?q=PLC&wh={self.gsby.pk}")
        self.assertEqual(r.json()["results"][0]["free"], 0.0)

    def test_list_covers_sales_excludes_opname(self):
        header = {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby, "tax_enabled": False}
        s, _ = ss.save_draft(self.users["sales"], header, [{"product": self.product, "qty": D("2"),
                                                            "unit_price": D("1000"), "discount_percent": D("0")}])
        ss.confirm_sale(s.pk, self.users["sales"])                            # ready → stok dipotong (Penjualan)
        inv.adjust_to_count(self.product2, self.gsby, D("95"), self.users["gudang"], "opname")
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("issue_list"))
        types = {m.movement_type for m in r.context["page"]}
        self.assertEqual(types, {StockMovement.SALE})                         # opname tidak ikut
        r = self.client.get(reverse("issue_list") + "?jenis=manual")
        self.assertEqual(list(r.context["page"]), [])
        self.client.login(username="sales", password=PASSWORD)                # tanpa kelola stok
        self.assertEqual(self.client.get(reverse("issue_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("issue_list")).status_code, 200)
