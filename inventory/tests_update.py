"""Update stok: qty diganti dengan angka baru (bukan ditambah), selisih tercatat sebagai penyesuaian."""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from core.tests_base import PASSWORD, Fixtures

from . import services
from .models import StockLevel, StockMovement


def level(p, w):
    return StockLevel.objects.get(product=p, warehouse=w).qty


class StockUpdateTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def post(self, **fields):
        return self.client.post(reverse("stock_update"), {"next": "/barang/", **fields})

    def test_replace_qty_not_add(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("product_list"), {"update": "1"})
        self.assertTrue(r.context["update_mode"])
        self.assertContains(r, f'name="q-{self.product.pk}-{self.gsby.pk}"')
        p, k = self.product, f"{self.product.pk}-{self.gsby.pk}"
        r = self.post(**{f"q-{k}": "6", f"old-{k}": "10.00",
                         f"q-{self.product2.pk}-{self.gsby.pk}": "100", f"old-{self.product2.pk}-{self.gsby.pk}": "100.00",
                         f"q-{p.pk}-{self.gjkt.pk}": "3", f"old-{p.pk}-{self.gjkt.pk}": "0.00", "reason": "hitung ulang"})
        self.assertRedirects(r, "/barang/", fetch_redirect_response=False)
        self.assertEqual(level(p, self.gsby), Decimal("6"))          # diganti 10 → 6, bukan 10 + 6
        self.assertEqual(level(p, self.gjkt), Decimal("3"))
        self.assertEqual(level(self.product2, self.gsby), Decimal("100"))   # tidak berubah → tidak dicatat
        m = StockMovement.objects.filter(movement_type=StockMovement.ADJUST, reference="Update stok")
        self.assertEqual(sorted(m.values_list("qty_change", flat=True)), [Decimal("-4"), Decimal("3")])
        self.assertEqual(m.first().reason, "hitung ulang")

    def test_skip_when_stock_changed_since_page_opened(self):
        self.client.login(username="gudang", password=PASSWORD)
        k = f"{self.product.pk}-{self.gsby.pk}"
        services.stock_out(self.product, self.gsby, Decimal("1"), self.users["gudang"], reason="jual")   # 10 → 9
        r = self.post(**{f"q-{k}": "20", f"old-{k}": "10.00"})
        self.assertEqual(level(self.product, self.gsby), Decimal("9"))
        msgs = [str(x) for x in r.wsgi_request._messages]
        self.assertTrue(any("sudah berubah" in x for x in msgs), msgs)

    def test_negative_rejected_and_permissions(self):
        self.client.login(username="gudang", password=PASSWORD)
        k = f"{self.product.pk}-{self.gsby.pk}"
        self.post(**{f"q-{k}": "-1", f"old-{k}": "10"})
        self.assertEqual(level(self.product, self.gsby), Decimal("10"))
        # Sales tidak boleh update stok & tidak melihat tombolnya
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.post(**{f"q-{k}": "1", f"old-{k}": "10"}).status_code, 403)
        self.assertFalse(self.client.get(reverse("product_list"), {"update": "1"}).context["update_mode"])
        self.assertEqual(level(self.product, self.gsby), Decimal("10"))

    def test_detail_page(self):
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("product_detail", args=[self.product.pk]), {"update": "1"})
        self.assertContains(r, f'name="q-{self.product.pk}-{self.gsby.pk}"')


class StockUpdateExcelTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def xlsx(self, rows):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["SKU", "Nama", "Satuan", "Stok"])
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return SimpleUploadedFile("stok.xlsx", buf.getvalue())

    def test_template_upload_preview_and_replace(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("stock_update_template"), {"gudang": self.gsby.pk})
        self.assertIn("spreadsheet", r["Content-Type"])
        f = self.xlsx([["plc-1", "PLC Uji", "unit", 4], ["KBL-1", "Kabel", "meter", 100], ["NEW-9", "Barang baru", "pcs", 3]])
        r = self.client.post(reverse("stock_import"), {"mode": "update", "gudang": self.gsby.pk, "file": f})
        res = r.context["result"]
        self.assertEqual((len(res["changes"]), res["same"], res["new"]), (2, 1, 1))
        self.assertContains(r, "Ganti 2 stok")
        self.assertEqual(level(self.product, self.gsby), Decimal("10"))     # belum berubah sebelum disimpan
        self.client.post(reverse("stock_import"), {"confirm": r.context["token"], "gudang": self.gsby.pk, "reason": ""})
        self.assertEqual(level(self.product, self.gsby), Decimal("4"))      # diganti, bukan 10 + 4
        self.assertEqual(level(self.product2, self.gsby), Decimal("100"))
        from .models import Product
        self.assertEqual(level(Product.objects.get(sku="NEW-9"), self.gsby), Decimal("3"))
        self.assertTrue(StockMovement.objects.filter(reference="Update stok", qty_change=Decimal("-6")).exists())

    def test_old_mode_still_opening_only(self):
        self.client.login(username="gudang", password=PASSWORD)
        f = self.xlsx([["PLC-1", "PLC Uji", "unit", 4]])
        r = self.client.post(reverse("stock_import"), {"gudang": self.gsby.pk, "file": f})
        self.assertEqual(len(r.context["result"]["skipped"]), 1)          # stok awal: yang sudah ada stok dilewati


class ManualBookingTests(Fixtures, TestCase):
    """v1.9.86: booking stok manual dari detail barang."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def book(self, qty, who="PT Dharma — Pak Andi", wh=None, **kw):
        import datetime as dt

        from django.utils import timezone
        return self.client.post(reverse("product_booking", args=[self.product.pk]), {
            "warehouse": (wh or self.gsby).pk, "qty": qty, "for_whom": who,
            "valid_until": (timezone.localdate() + dt.timedelta(days=3)).isoformat(), **kw})

    def test_manual_booking_reduces_available_and_release(self):
        from .booking import booked_map
        from .models import StockBooking
        self.client.login(username="sales", password=PASSWORD)          # sales cabang SBY
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertContains(r, "Simpan booking")
        self.book("4")
        b = StockBooking.objects.get()
        self.assertEqual((b.qty, b.customer_name, b.quotation), (Decimal("4"), "PT Dharma — Pak Andi", None))
        self.assertEqual(level(self.product, self.gsby), Decimal("10"))   # stok fisik tetap
        self.assertEqual(booked_map()[(self.product.pk, self.gsby.pk)], Decimal("4"))
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertContains(r, "PT Dharma")
        self.assertContains(r, "manual")
        # melebihi tersedia (6) ditolak; tanpa 'untuk siapa' ditolak
        self.book("7")
        self.book("1", who="")
        self.assertEqual(StockBooking.objects.count(), 1)
        # gudang cabang lain tidak boleh untuk sales SBY
        self.assertEqual(self.book("1", wh=self.gjkt).status_code, 403)
        # lepas
        self.client.post(reverse("booking_release", args=[b.pk]))
        self.assertEqual(booked_map(), {})
        # karyawan (tanpa akses stok) tidak bisa
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.book("1").status_code, 403)
