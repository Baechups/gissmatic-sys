import uuid
from decimal import Decimal


from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures

from . import services
from .models import StockLevel, StockMovement


def level(p, wh):
    return StockLevel.objects.get(product=p, warehouse=wh).qty


class StockTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_opening_only_once(self):
        with self.assertRaises(BusinessError):
            services.record_opening(self.product, self.gsby, 5, self.users["gudang"])
        services.record_opening(self.product, self.gjkt, 3, self.users["gudang"])
        self.assertEqual(level(self.product, self.gjkt), 3)

    def test_in_out_adjust_and_history(self):
        g = self.users["gudang"]
        services.stock_in(self.product, self.gsby, 5, g, "PO-123", "Pembelian")
        self.assertEqual(level(self.product, self.gsby), 15)
        services.stock_out(self.product, self.gsby, 2, g, "", "Barang rusak")
        self.assertEqual(level(self.product, self.gsby), 13)
        m = services.adjust_to_count(self.product, self.gsby, 11, g, "Hasil opname Oktober")
        self.assertEqual(m.qty_change, -2)
        self.assertEqual(level(self.product, self.gsby), 11)
        last = StockMovement.objects.filter(product=self.product).first()
        self.assertEqual(last.balance_after, 11)
        self.assertEqual(last.created_by, g)
        self.assertEqual(last.reason, "Hasil opname Oktober")

    def test_negative_stock_prevented(self):
        with self.assertRaises(BusinessError):
            services.stock_out(self.product, self.gsby, 11, self.users["gudang"], "", "Coba")
        self.assertEqual(level(self.product, self.gsby), 10)
        with self.assertRaises(BusinessError):
            services.transfer(self.product, self.gjkt, self.gsby, 1, self.users["gudang"], "Coba")

    def test_db_allows_negative_for_indent(self):
        # v1.9.74: saldo boleh minus (surat jalan barang indent); pengecekan ada di apply_movement
        StockLevel.objects.filter(product=self.product, warehouse=self.gsby).update(qty=Decimal("-1"))
        self.assertEqual(level(self.product, self.gsby), -1)

    def test_out_requires_reason(self):
        with self.assertRaises(BusinessError):
            services.stock_out(self.product, self.gsby, 1, self.users["gudang"], "", "")

    def test_transfer_is_atomic(self):
        services.transfer(self.product, self.gsby, self.gjkt, 4, self.users["gudang"], "Kebutuhan proyek Jakarta")
        self.assertEqual(level(self.product, self.gsby), 6)
        self.assertEqual(level(self.product, self.gjkt), 4)
        self.assertEqual(StockMovement.objects.filter(movement_type__startswith="transfer").count(), 2)

    def test_low_stock_alert(self):
        services.stock_out(self.product, self.gsby, 8, self.users["gudang"], "", "Rusak")  # sisa 2 = min
        low = list(services.low_stock_levels())
        self.assertTrue(any(lv.product_id == self.product.pk and lv.warehouse_id == self.gsby.pk for lv in low))

    def test_http_double_submit_records_once(self):
        self.client.login(username="gudang", password=PASSWORD)
        token = str(uuid.uuid4())
        data = {"token": token, "product": self.product.pk, "warehouse": self.gsby.pk, "qty": "3",
                "reference": "SJ-1", "reason": "Masuk"}
        r1 = self.client.post(reverse("movement_new", args=["in"]), data)
        r2 = self.client.post(reverse("movement_new", args=["in"]), data)
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(level(self.product, self.gsby), 13)

    def test_http_negative_shows_error(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.post(reverse("movement_new", args=["out"]), {
            "token": str(uuid.uuid4()), "product": self.product.pk, "warehouse": self.gsby.pk, "qty": "50",
            "reason": "Coba"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "tidak cukup")
        self.assertEqual(level(self.product, self.gsby), 10)

    def test_stock_export(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("product_list") + "?export=csv")
        self.assertIn("PLC-1", r.content.decode("utf-8"))
        r = self.client.get(reverse("movement_list") + "?export=xlsx")
        self.assertEqual(r.status_code, 200)

    def test_no_price_in_stock_module(self):
        for role in ["gudang", "owner"]:
            self.client.logout()
            self.client.login(username=role, password=PASSWORD)
            for url in [reverse("product_list"), reverse("product_detail", args=[self.product.pk]),
                        reverse("product_create")]:
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertNotContains(r, "Harga jual")
                self.assertNotContains(r, "1.000.000")
            r = self.client.get(reverse("product_list") + "?export=csv")
            self.assertNotIn("Harga", r.content.decode("utf-8"))


class StockImportWebTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def _csv(self, text):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile("stok.csv", text.encode(), content_type="text/csv")

    def test_parse_plan_apply_csv(self):
        from inventory import stockimport as si
        from inventory.models import Product, StockLevel
        import tempfile, os
        data = "SKU,Nama,Kategori,Satuan,Stok\nABC-1,Barang A,TES,pcs,5\nABC-1,Barang A,TES,pcs,2\nNEW-9,Barang Baru,TES,unit,3\n"
        pth = os.path.join(tempfile.gettempdir(), "t_imp.csv"); open(pth,"w").write(data)
        rows, warn = si.parse(pth, "stok.csv")
        self.assertEqual(len(rows), 2)  # ABC-1 digabung
        self.assertEqual(next(r for r in rows if r["sku"]=="ABC-1")["stok"], 7)
        pl = si.plan(rows, self.gsby)
        self.assertEqual(pl["stock_lines"], 2)
        st = si.apply(rows, self.gsby, self.users["gudang"])
        self.assertEqual(st["stok_dicatat"], 2)
        self.assertTrue(Product.objects.filter(sku="NEW-9").exists())
        lvl = StockLevel.objects.get(product__sku="ABC-1", warehouse=self.gsby)
        self.assertEqual(lvl.qty, 7)

    def test_web_upload_preview_and_confirm(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.post(reverse("stock_import"), {"gudang": self.gsby.pk,
            "file": self._csv("Order No.,Description,Qty\nXZ-1,Item X,4\n")})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "dicatat")
        token = r.context["token"]
        r2 = self.client.post(reverse("stock_import"), {"confirm": token, "gudang": self.gsby.pk})
        self.assertEqual(r2.status_code, 302)
        from inventory.models import StockLevel
        self.assertEqual(StockLevel.objects.get(product__sku="XZ-1", warehouse=self.gsby).qty, 4)
