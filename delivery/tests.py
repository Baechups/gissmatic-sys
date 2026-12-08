import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD
from inventory.models import StockLevel
from sales import services as sales_services
from sales.tests import SaleMixin

from . import services
from .models import SerialNumber


def level(p, wh):
    return StockLevel.objects.get(product=p, warehouse=wh).qty


class DeliveryTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def confirmed(self, qty="3"):
        s = self.make_sale(qty=qty)
        sales_services.confirm_sale(s.pk, self.users["sales"])
        s.refresh_from_db()
        return s

    def test_lines_keep_sale_order_with_serials(self):
        """v1.10.49: urutan barang SJ (layar, PDF, Excel) = urutan baris penjualan, bukan urutan id barang."""
        from .sj_excel import from_delivery
        header = {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby,
                  "tax_enabled": False, "customer_po": "", "notes": ""}
        lines = [{"product": p, "qty": Decimal("1"), "unit_price": p.sell_price, "discount_percent": Decimal("0")}
                 for p in (self.product2, self.product)]          # product2 dibuat belakangan (id lebih besar)
        s, _ = sales_services.save_draft(self.users["sales"], header, lines)
        sales_services.confirm_sale(s.pk, self.users["sales"])
        sl = list(s.lines.all())
        d, _ = services.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                        [{"sale_line": sl[0], "qty": 1, "serial_numbers": "SN-KABEL"},
                                         {"sale_line": sl[1], "qty": 1, "serial_numbers": "SN-PLC"}])
        self.assertEqual([(l.product_sku, l.serial_numbers) for l in d.lines.all()],
                         [("KBL-1", "SN-KABEL"), ("PLC-1", "SN-PLC")])
        import io

        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(from_delivery(d))).worksheets[0]
        self.assertEqual((ws["E11"].value, ws["E12"].value), ("KBL-1", "PLC-1"))
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_detail", args=[d.pk]))
        html = r.content.decode()
        self.assertLess(html.index("KBL-1"), html.index("PLC-1"))

    def test_serials_partial_and_unique(self):
        s = self.confirmed("3")
        d1 = self.deliver(s, "2", sn="SN001, SN002")
        self.assertEqual(SerialNumber.objects.filter(is_active=True).count(), 2)
        self.assertEqual(services.delivery_status(s), "partial")
        with self.assertRaises(BusinessError):     # lebih banyak SN daripada qty
            self.deliver(s, "1", sn="SN003\nSN004")
        s2 = self.confirmed("1")
        with self.assertRaises(BusinessError):     # SN sama untuk barang sama sudah terkirim
            self.deliver(s2, "1", sn="sn001")
        self.deliver(s, "1", sn="SN003")
        self.assertEqual(services.delivery_status(s), "done")
        services.void_delivery(d1.pk, self.users["admin"], "Retur barang rusak")
        self.assertEqual(services.delivery_status(s), "partial")
        self.deliver(s2, "1", sn="SN001")          # SN lepas setelah SJ dibatalkan
        self.assertEqual(level(self.product, self.gsby), 10 - 3 - 1)   # v1.9.88: dipotong saat konfirmasi (3 + 1)

    def test_sale_line_serials_prefill_delivery_form(self):
        s = self.confirmed("2")
        line = s.lines.get()
        self.client.login(username="sales", password=PASSWORD)
        self.client.post(reverse("sale_serials", args=[s.pk]), {f"sn-{line.pk}": "AA1\nAA2"})
        line.refresh_from_db()
        self.assertEqual(line.serial_numbers, "AA1\nAA2")
        with self.assertRaises(BusinessError):
            services.update_sale_serials(s.pk, None, {line.pk: "A\nB\nC"})
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertContains(r, "AA1\nAA2")
        self.assertNotContains(r, "1.000.000")      # gudang tidak melihat harga
        r = self.client.get(reverse("delivery_list"))
        self.assertContains(r, s.number)

    def _check_pdf(self, d):
        """PDF surat jalan: WeasyPrint diganti tiruan (pustaka GTK tidak ada di Windows dev)."""
        import sys
        import types
        from unittest import mock
        seen = {}

        class FakeHTML:
            def __init__(self, string, base_url=None):
                seen["html"] = string

            def write_pdf(self):
                return b"%PDF-fake"
        with mock.patch.dict(sys.modules, {"weasyprint": types.SimpleNamespace(HTML=FakeHTML)}):
            r = self.client.get(reverse("delivery_pdf", args=[d.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertIn(".pdf", r["Content-Disposition"])
        self.assertIn(d.number, seen["html"])
        self.assertIn("DELIVERY ORDER", seen["html"])

    def test_pdf_detail_warranty_and_permissions(self):
        s = self.confirmed("1")
        d = self.deliver(s, sn="WX-778899")
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_xlsx", args=[d.pk]))
        self.assertEqual(r.content[:2], b"PK")
        import io

        import openpyxl
        ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
        self.assertEqual(ws["L4"].value, d.number)            # cetakan v1.9.75
        self.assertEqual(ws["E11"].value, "PLC-1")
        self.assertIn("WX-778899", ws["F11"].value)
        r = self.client.get(reverse("delivery_detail", args=[d.pk]))
        self.assertContains(r, "DELIVERY ORDER")
        self.assertContains(r, reverse("delivery_pdf", args=[d.pk]))     # pilih Excel / PDF
        self._check_pdf(d)
        self.assertContains(r, "WX-778899")
        r = self.client.get(reverse("warranty"), {"sn": "778899"})
        self.assertContains(r, d.number)
        self.assertContains(r, "Berlaku s/d")
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("delivery_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("warranty")).status_code, 403)

    def test_sale_detail_shows_delivery(self):
        s = self.confirmed("2")
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "Belum dikirim")
        d = self.deliver(s, "1")
        r = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(r, d.number)
        self.assertContains(r, "Terkirim sebagian")

    def test_delivery_requires_confirmed_and_date(self):
        s = self.make_sale(qty="1")
        with self.assertRaises(BusinessError):
            self.deliver(s)
        sales_services.confirm_sale(s.pk, self.users["sales"])
        from delivery.services import create_delivery
        with self.assertRaises(BusinessError):
            create_delivery(None, s.pk, {"date": s.date - dt.timedelta(days=1)},
                            [{"sale_line": s.lines.get(), "qty": Decimal("1")}])


class DeliveryDateWindowTests(__import__("unittest").TestCase):
    def test_up_to_seven_days_ahead(self):
        import datetime as dt

        from django.utils import timezone

        from .views import MAX_DAYS_AHEAD
        self.assertEqual(MAX_DAYS_AHEAD, 7)
        today = timezone.localdate()
        import delivery.views as v
        form_cls = next(c for c in vars(v).values() if isinstance(c, type) and hasattr(c, "clean_date"))
        for delta, ok in ((0, True), (1, True), (7, True), (8, False)):
            f = form_cls.__new__(form_cls)
            f.cleaned_data = {"date": today + dt.timedelta(days=delta)}
            if ok:
                self.assertEqual(f.clean_date(), today + dt.timedelta(days=delta))
            else:
                from django import forms
                with self.assertRaises(forms.ValidationError):
                    f.clean_date()


class DeliveryEditTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def _sale2(self):
        """Penjualan 2 barang: PLC-1 qty 3, KBL-1 qty 5 (stok awal 10 & 100 di GSBY)."""
        s, _ = sales_services.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                              "warehouse": self.gsby, "customer_po": "", "notes": ""},
                                         [{"product": self.product, "qty": Decimal("3"), "unit_price": Decimal("1000"), "discount_percent": Decimal("0")},
                                          {"product": self.product2, "qty": Decimal("5"), "unit_price": Decimal("10"), "discount_percent": Decimal("0")}])
        sales_services.confirm_sale(s.pk, self.users["sales"])
        return s

    def test_edit_qty_sn_header_and_stock(self):
        s = self._sale2()
        l1, l2 = list(s.lines.order_by("id"))
        d, _ = services.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                        [{"sale_line": l1, "qty": 2, "serial_numbers": "A1\nA2"}])
        # v1.9.88: stok sudah dipotong saat konfirmasi (PLC 3, KBL 5) — ubah/batal SJ tidak mengubah stok
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))
        # tambah qty + ganti S/N + ubah header + tambah barang lain
        services.update_delivery(self.users["gudang"], d.pk, {"ship_to_name": "PT Baru", "vehicle": "L 1234 AB"},
                                 [{"sale_line": l1, "qty": 3, "serial_numbers": "A1\nA3\nA4"},
                                  {"sale_line": l2, "qty": 4, "serial_numbers": ""}])
        d.refresh_from_db()
        self.assertEqual(d.ship_to_name, "PT Baru")
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))
        self.assertEqual(level(self.product2, self.gsby), Decimal("95"))
        self.assertEqual(sorted(SerialNumber.objects.filter(delivery_line__delivery=d).values_list("serial", flat=True)),
                         ["A1", "A3", "A4"])
        # kurangi qty & keluarkan barang (qty 0)
        services.update_delivery(self.users["gudang"], d.pk, {},
                                 [{"sale_line": l1, "qty": 1, "serial_numbers": "A1"}, {"sale_line": l2, "qty": 0}])
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))
        self.assertEqual(level(self.product2, self.gsby), Decimal("95"))
        self.assertEqual(d.lines.count(), 1)
        self.assertEqual(d.number, services.Delivery.objects.get(pk=d.pk).number)
        # batal SJ → pesanan masih aktif, stok tetap terpotong
        number = d.number
        services.void_delivery(d.pk, self.users["gudang"], "salah kirim")
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))
        self.assertEqual(level(self.product2, self.gsby), Decimal("95"))
        # v1.10.72: nomor SJ batal diberi akhiran -BATAL -> nomor asli bisa dipakai lagi
        d.refresh_from_db()
        self.assertEqual(d.number, number + "-BATAL")
        self.assertEqual(services.suggest_number(s), number)
        d2, _ = services.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate(), "number": number},
                                         [{"sale_line": l1, "qty": 1}])
        self.assertEqual(d2.number, number)
        services.void_delivery(d2.pk, self.users["gudang"], "salah kirim lagi")
        d2.refresh_from_db()
        self.assertEqual(d2.number, number + "-BATAL2")

    def test_edit_limits(self):
        s = self._sale2()
        l1, l2 = list(s.lines.order_by("id"))
        d, _ = services.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                        [{"sale_line": l1, "qty": 2}])
        with self.assertRaises(BusinessError):        # melebihi pesanan
            services.update_delivery(self.users["gudang"], d.pk, {}, [{"sale_line": l1, "qty": 4}])
        with self.assertRaises(BusinessError):        # semua 0
            services.update_delivery(self.users["gudang"], d.pk, {}, [{"sale_line": l1, "qty": 0}])
        with self.assertRaises(BusinessError):        # S/N lebih banyak dari qty
            services.update_delivery(self.users["gudang"], d.pk, {}, [{"sale_line": l1, "qty": 1, "serial_numbers": "X\nY"}])
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))

    def test_edit_page_and_post(self):
        s = self._sale2()
        l1, l2 = list(s.lines.order_by("id"))
        d, _ = services.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                        [{"sale_line": l1, "qty": 2}])
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_edit", args=[d.pk]))
        self.assertContains(r, f"Ubah surat jalan {d.number}")
        self.assertContains(r, "Simpan perubahan")
        post = {"date": timezone.localdate().isoformat(), "ship_to_name": "PT Ubah", "attn": "", "phone": "",
                "ship_to_address": "", "customer_po": "PO-9", "vehicle": "", "notes": "",
                f"qty-{l1.pk}": "1", f"sn-{l1.pk}": "Z9", f"qty-{l2.pk}": "0", f"sn-{l2.pk}": ""}
        r = self.client.post(reverse("delivery_edit", args=[d.pk]), post)
        self.assertEqual(r.status_code, 302)
        d.refresh_from_db()
        self.assertEqual((d.ship_to_name, d.customer_po, d.lines.get().qty), ("PT Ubah", "PO-9", Decimal("1")))
        self.assertEqual(level(self.product, self.gsby), Decimal("7"))

class IndentTabTests(SaleMixin, TestCase):
    """v1.10.11: tab "Menunggu barang (indent)" — barang pesanan terkonfirmasi yang stoknya belum ada di gudang."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def order(self, product, qty, date=None):
        s, _ = sales_services.save_draft(self.users["sales"], {
            "date": date or timezone.localdate(), "customer": self.customer, "warehouse": self.gsby, "customer_po": "PO-X",
            "notes": ""}, [{"product": product, "qty": Decimal(qty), "unit_price": Decimal("1000"), "discount_percent": Decimal("0")}])
        sales_services.confirm_sale(s.pk, self.users["sales"])
        s.refresh_from_db()
        return s

    def waiting(self):
        return {(l.sale.number, l.product_sku): l.waiting for l in services.indent_lines()}

    def test_indent_rows_partial_fifo_and_receipt(self):
        from inventory.models import Product
        from inventory.services import record_opening
        from purchasing.services import create_receipt
        a = Product.objects.create(sku="IND-A", name="Indent A", unit="pcs")                 # stok 0
        b = Product.objects.create(sku="IND-B", name="Indent B", unit="pcs")
        c = Product.objects.create(sku="IND-C", name="Indent C", unit="pcs")
        record_opening(b, self.gsby, Decimal("2"), self.users["gudang"])
        record_opening(c, self.gsby, Decimal("3"), self.users["gudang"])
        s1 = self.order(a, "3")
        s2 = self.order(b, "4")
        self.order(c, "3", timezone.localdate() - dt.timedelta(days=2))
        new = self.order(c, "2")
        self.assertEqual(self.waiting(), {(s1.number, "IND-A"): Decimal("3"), (s2.number, "IND-B"): Decimal("2"),
                                          (new.number, "IND-C"): Decimal("2")})        # pesanan lama dapat stok duluan
        # kirim 2 yang ready → sisa 2 tetap menunggu
        services.create_delivery(self.users["gudang"], s2.pk, {"date": timezone.localdate()},
                                 [{"sale_line": s2.lines.get(), "qty": Decimal("2"), "serial_numbers": ""}])
        self.assertEqual(self.waiting()[(s2.number, "IND-B")], Decimal("2"))
        # barang datang → baris hilang sendiri
        create_receipt(self.users["gudang"], {"date": timezone.localdate(), "supplier": "Vendor"},
                       [{"type_code": "IND-C", "qty": Decimal("2"), "warehouse": self.gsby},
                        {"type_code": "IND-B", "qty": Decimal("1"), "warehouse": self.gsby}])
        w = self.waiting()
        self.assertNotIn((new.number, "IND-C"), w)
        self.assertEqual(w[(s2.number, "IND-B")], Decimal("1"))
        # halaman: tab + angka, per barang & per pesanan; cabang lain tidak melihat
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_list"), {"tab": "indent"})
        # v1.10.34 tab PO Indent: barang indent tetap tampil sampai dikirim (IND-C sudah datang lengkap, belum dikirim)
        self.assertEqual(r.context["indent_count"], 3)
        self.assertContains(r, "PO Indent")
        self.assertContains(r, s1.number)
        self.assertContains(r, "Indent — sudah datang lengkap")
        self.assertEqual({g["sku"]: g["waiting"] for g in r.context["shortage"]}, {"IND-A": Decimal("3"), "IND-B": Decimal("1")})
        self.assertEqual(len(self.client.get(reverse("delivery_list"), {"tab": "indent", "q": s2.number}).context["groups"]), 1)
        self.assertEqual(self.client.get(reverse("delivery_list"), {"tab": "pending"}).context["indent_count"], 3)
        from django.contrib.auth.models import Group

        from accounts.models import User
        from core.models import Branch
        u = User.objects.create_user(username="gjkt", password=PASSWORD, branch=Branch.objects.get(code="JKT"))
        u.groups.add(Group.objects.get(name="gudang"))
        self.client.login(username="gjkt", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("delivery_list"), {"tab": "indent"}).context["groups"], [])

