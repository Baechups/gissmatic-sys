import datetime as dt
import os
import tempfile

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures
from inventory.models import Product, StockLevel, StockMovement

from . import services
from .excel import guess_date, import_workbook
from .models import PurchaseOrder, PurchaseOrderLine, Receipt, ReceiptLine


def level(p, wh):
    return StockLevel.objects.get(product=p, warehouse=wh).qty


def make_del_order(path, extra_rows=()):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ORDER 2026"
    ws.append([None, None, None, "ORDER – 2026"])
    ws.append([None, "NO PO", "NO", "TIPE", "QTY", "QTY", "DEL.", "SURAT JALAN", "BOOKINGAN"])
    ws.append([None, None, None, None, "ORD", "DTG", "DATE", None, None])
    ws.append([])
    rows = [
        # grup 1: datang lengkap sebelum cutoff (riwayat)
        [1, "DRAFT INDENT PA - 7 AGUSTUS 2025", 1, "PLC-1", 5, 5, dt.datetime(2025, 11, 5), "GISS25-1", "3PC STOCK; 2PC CUST-A"],
        # partial: 4 dipesan, datang 2 sesudah cutoff, sisa 2 datang lagi
        [None, "(Partial Delivery)", 2, "KBL-1", 4, 2, dt.datetime(2026, 10, 25), "GISS26-9", "2PC CUST-B"],
        [None, None, 2, "KBL-1", -2, 1, dt.datetime(2026, 10, 27), "GISS26-10", "STOCK"],
        # grup 2: belum datang + baris cancel
        [2, "SSS24JUL26-CP-S", 1, "NEW-TYPE-1", 10, None, None, None, "4PC CUST-C"],
        [None, "SSS24JUL26-CP-S", "X", "OLD-1", 1, None, "PO CANCEL - BARANG HABIS", None, None],
        # sub-judul di tengah sheet harus diabaikan
        [3, "DRAFT LAIN - 1 SEPT 2026", 0, "TYPE", "QTY", "SHIP 1", "SHIP 2", None, None],
    ] + list(extra_rows)
    for r in rows:
        ws.append(r)
    mj = wb.create_sheet("MJ-2026")
    mj.append(["MJ - 2026"])
    mj.append(["NO", "TIPE", "QTY", "UOM", "DATE", "SURAT JALAN", "U/ CUSTOMER", "SUPP", "NOTE"])
    mj.append([])
    mj.append([1, "PLC-1", 2, "PC", dt.datetime(2026, 10, 30), "MJ-100/2026", "2PC DHARMA", "SPL", "GIS-SPL"])
    wb.create_sheet("S7-1200 G2").append(["CPU type", None, "Article numer"])
    wb.save(path)


class POAndReceiptTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_manual_po_receipt_auto_match_and_void(self):
        po = services.create_po(self.users["gudang"], {"supplier": "ORDER", "title": "Indent Okt",
                                                       "order_date": dt.date(2026, 10, 1)},
                                [{"type_code": "PLC-1", "qty": 5, "booking": "2PC CUST"}])
        line = po.lines.get()
        self.assertEqual(line.status, "waiting")
        r = services.create_receipt(self.users["gudang"], {"date": timezone.localdate(), "supplier": "ORDER",
                                                           "supplier_doc": "DN-1"},
                                    [{"type_code": "plc-1", "qty": 3, "warehouse": self.gsby},
                                     {"type_code": "PLC-1", "qty": 1, "warehouse": self.gjkt}])
        line.refresh_from_db()
        self.assertEqual((line.qty_received, line.status, line.outstanding), (4, "partial", 1))
        self.assertEqual(level(self.product, self.gsby), 13)
        self.assertEqual(level(self.product, self.gjkt), 1)
        services.void_receipt(r.pk, self.users["admin"], "Salah input SJ")
        services.void_receipt(r.pk, self.users["admin"], "Salah input SJ")
        line.refresh_from_db()
        self.assertEqual(line.qty_received, 0)
        self.assertEqual(level(self.product, self.gsby), 10)
        self.assertEqual(StockMovement.objects.filter(movement_type="receipt_void").count(), 2)

    def test_receipt_creates_unknown_product(self):
        services.create_receipt(self.users["gudang"], {"date": timezone.localdate()},
                                [{"type_code": "6ES7999-NEW", "qty": 2, "warehouse": self.gsby}])
        p = Product.objects.get(sku="6ES7999-NEW")
        self.assertEqual(level(p, self.gsby), 2)

    def test_cancel_line(self):
        po = services.create_po(None, {"supplier": "SPL"}, [{"type_code": "X1", "qty": 2}])
        with self.assertRaises(BusinessError):
            services.cancel_po_line(po.lines.get().pk, None, "")
        services.cancel_po_line(po.lines.get().pk, None, "obsolete")
        self.assertEqual(po.lines.get().outstanding, 0)

    def test_permissions(self):
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("order_list")).status_code, 403)
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("order_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("receipt_create")).status_code, 403)   # sales hanya lihat
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("receipt_create")).status_code, 200)

    def test_http_receipt_from_po_double_click(self):
        po = services.create_po(None, {"supplier": "ORDER"}, [{"type_code": "PLC-1", "qty": 5}])
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("receipt_create") + f"?po={po.pk}")
        self.assertContains(r, "PLC-1")
        line = po.lines.get()
        data = {"token": "a" * 32, "date": timezone.localdate().isoformat(), "supplier": "ORDER", "supplier_doc": "DN-5",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "warehouse": str(self.gsby.pk),
                "lines-0-po_line": str(line.pk), "lines-0-type_code": "PLC-1", "lines-0-qty": "5"}
        self.client.post(reverse("receipt_create"), data)
        self.client.post(reverse("receipt_create"), data)
        self.assertEqual(Receipt.objects.count(), 1)
        line.refresh_from_db()
        self.assertEqual(line.status, "complete")
        self.assertEqual(level(self.product, self.gsby), 15)

    def test_http_receipt_into_chosen_warehouse(self):
        """Satu qty per baris; gudang penerima dipilih di kepala form (bawaan: gudang cabang pengguna)."""
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("receipt_create"))
        self.assertEqual(r.context["header"]["warehouse"].value(), self.gsby.pk)
        data = {"token": "d" * 32, "date": timezone.localdate().isoformat(), "supplier_doc": "DN-6",
                "warehouse": str(self.gjkt.pk),
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-type_code": "PLC-1", "lines-0-qty": "2"}
        self.assertEqual(self.client.post(reverse("receipt_create"), data).status_code, 302)
        rl = ReceiptLine.objects.get()
        self.assertEqual((rl.warehouse, rl.qty), (self.gjkt, 2))
        self.assertEqual((level(self.product, self.gsby), level(self.product, self.gjkt)), (10, 2))
        data.update({"token": "e" * 32, "lines-0-qty": ""})
        self.assertContains(self.client.post(reverse("receipt_create"), data), "Isi qty barang masuk.")


class ReceiptBookingTests(Fixtures, TestCase):
    """v1.10.78: booking customer langsung dari form Barang masuk (beberapa customer per barang, sisa = stok bebas)."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def post(self, book, token="b" * 32, qty="10"):
        import json
        self.client.login(username="gudang", password=PASSWORD)
        return self.client.post(reverse("receipt_create"), {
            "token": token, "date": timezone.localdate().isoformat(), "supplier": "SPL", "supplier_doc": "PJL-1",
            "booking_until": (timezone.localdate() + dt.timedelta(days=7)).isoformat(), "warehouse": str(self.gsby.pk),
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-type_code": "PLC-1", "lines-0-qty": qty, "lines-0-book": json.dumps(book)})

    def test_receipt_books_per_customer_and_void_releases(self):
        from inventory.booking import active, available
        r = self.post([{"c": "WIDATRA", "q": "5"}, {"c": "PT ABC", "q": "2"}, {"c": "", "q": ""}])
        self.assertEqual(r.status_code, 302)
        rec = Receipt.objects.get()
        books = active().filter(product=self.product, warehouse=self.gsby).order_by("customer_name")
        self.assertEqual([(b.customer_name, b.qty) for b in books], [("PT ABC", 2), ("WIDATRA", 5)])
        self.assertTrue(all(b.receipt_line.receipt_id == rec.pk for b in books))
        self.assertEqual(level(self.product, self.gsby), 20)
        self.assertEqual(available(self.product, self.gsby), 13)
        self.assertEqual(rec.lines.get().booking, "WIDATRA 5, PT ABC 2")
        page = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertContains(page, f"barang masuk {rec.number}")
        services.void_receipt(rec.pk, self.users["admin"], "Salah input SJ")
        self.assertFalse(active().filter(product=self.product).exists())

    def test_booking_over_qty_rejected(self):
        from inventory.models import StockBooking
        r = self.post([{"c": "WIDATRA", "q": "8"}, {"c": "PT ABC", "q": "3"}])
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "melebihi qty masuk")
        r = self.post([{"c": "", "q": "2"}], token="c" * 32)
        self.assertContains(r, "Isi nama customer")
        self.assertFalse(Receipt.objects.exists())
        self.assertFalse(StockBooking.objects.exists())

    def test_form_shows_booking_controls(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("receipt_create"))
        self.assertContains(r, "+ Booking customer")
        self.assertContains(r, 'name="booking_until"')
        self.assertContains(r, "js/receiptbook.js")


class ExcelImportTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        make_del_order(self.path)

    def tearDown(self):
        os.unlink(self.path)

    def test_guess_date(self):
        self.assertEqual(guess_date("DRAFT INDENT PA - 7 AGUSTUS 2025"), dt.date(2025, 8, 7))
        self.assertEqual(guess_date("SSS24JUL26-CP-S"), dt.date(2026, 7, 24))
        self.assertEqual(guess_date("GIS11092025-BT-SPL"), dt.date(2025, 9, 11))

    def test_dry_run_changes_nothing(self):
        st = import_workbook(self.path, None, cutoff=dt.date(2026, 10, 21), dry_run=True)
        self.assertEqual(st["po_new"], 2)
        self.assertEqual(PurchaseOrder.objects.count(), 0)
        self.assertEqual(level(self.product2, self.gsby), 100)
        self.assertEqual(st["skipped_sheets"], ["S7-1200 G2"])

    def test_import_cutoff_history_stock_and_idempotent(self):
        st = import_workbook(self.path, self.users["gudang"], cutoff=dt.date(2026, 10, 21), dry_run=False)
        self.assertEqual(st["lines_new"], 4)
        self.assertEqual(st["lines_cancelled"], 1)
        # PLC-1 Nov 2025 = riwayat; KBL-1 25 & 27 Okt + MJ 30 Okt = menambah stok (semua ke gudang pengguna)
        self.assertEqual(st["history_lines"], 1)
        self.assertEqual(st["stock_lines"], 3)
        self.assertEqual(level(self.product, self.gsby), 12)       # +2 dari MJ, riwayat tidak menambah
        self.assertEqual(level(self.product2, self.gsby), 103)
        self.assertEqual(level(self.product2, self.gjkt), 0)
        kbl = PurchaseOrderLine.objects.get(type_code="KBL-1")
        self.assertEqual((kbl.qty_ordered, kbl.qty_received, kbl.status), (4, 3, "partial"))
        new = PurchaseOrderLine.objects.get(type_code="NEW-TYPE-1")
        self.assertEqual((new.status, new.booking), ("waiting", "4PC CUST-C"))
        self.assertTrue(PurchaseOrderLine.objects.get(type_code="OLD-1").is_cancelled)
        old = ReceiptLine.objects.get(type_code="PLC-1", receipt__supplier_doc="GISS25-1")
        self.assertEqual((old.qty, old.warehouse, old.affects_stock, old.booking),
                         (5, self.gsby, False, "3PC STOCK; 2PC CUST-A"))
        po = PurchaseOrder.objects.get(title="DRAFT INDENT PA - 7 AGUSTUS 2025")
        self.assertEqual(po.order_date, dt.date(2025, 8, 7))
        # unggah ulang file yang sama → tidak ada yang dobel
        st2 = import_workbook(self.path, None, cutoff=dt.date(2026, 10, 21), dry_run=False)
        self.assertEqual((st2["po_new"], st2["lines_new"], st2["stock_lines"], st2["history_lines"]), (0, 0, 0, 0))
        self.assertEqual(level(self.product2, self.gsby), 103)
        # file diperbarui dengan kedatangan baru → hanya baris baru yang masuk
        make_del_order(self.path, extra_rows=[[None, None, 2, "KBL-1", -1, 1, dt.datetime(2026, 11, 2), "GISS26-11", ""]])
        st3 = import_workbook(self.path, None, cutoff=dt.date(2026, 10, 21), dry_run=False)
        self.assertEqual(st3["stock_lines"], 1)
        kbl.refresh_from_db()
        self.assertEqual(kbl.status, "complete")

    def test_import_into_chosen_warehouse(self):
        st = import_workbook(self.path, self.users["gudang"], cutoff=dt.date(2026, 10, 21), warehouse=self.gjkt,
                             dry_run=False)
        self.assertEqual(st["stock_qty"], {self.gjkt.name: 5})
        self.assertEqual((level(self.product2, self.gsby), level(self.product2, self.gjkt)), (100, 3))
        self.assertEqual((level(self.product, self.gsby), level(self.product, self.gjkt)), (10, 2))

    def test_old_layout_with_split_columns_is_summed(self):
        """Format lama (beberapa pasang QTY + BOOKINGAN sesudah SURAT JALAN): qty datang masuk satu gudang,
        teks booking digabung; pembagian yang tidak cocok dengan qty datang dilewati dengan peringatan."""
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "ORDER 2026"
        ws.append([None, "NO PO", "NO", "TIPE", "QTY", "QTY", "DEL.", "SURAT JALAN", "QTY", "BOOKINGAN 1", "QTY", "BOOKINGAN 2"])
        ws.append([None, None, None, None, "ORD", "DTG", "DATE", None, "1", None, "2", None])
        ws.append([1, "ORDER LAMA - 1 OKT 2026", 1, "KBL-1", 5, 5, dt.datetime(2026, 10, 25), "SJ-A", 3, "3PC CUST-A", 2, "2PC CUST-B"])
        ws.append([None, None, 2, "PLC-1", 4, 4, dt.datetime(2026, 10, 25), "SJ-A", 1, None, 1, None])
        ws.append([None, None, 3, "PLC-1", 3, 3, dt.datetime(2026, 10, 26), "SJ-B", 2, None, None, None])
        wb.save(self.path)
        st = import_workbook(self.path, self.users["gudang"], cutoff=dt.date(2026, 10, 21), dry_run=False)
        self.assertEqual((st["lines_new"], st["stock_lines"], st["history_lines"]), (3, 2, 0))
        self.assertEqual((level(self.product2, self.gsby), level(self.product, self.gsby)), (105, 13))
        self.assertEqual((level(self.product2, self.gjkt), level(self.product, self.gjkt)), (0, 0))
        rl = ReceiptLine.objects.get(receipt__supplier_doc="SJ-A")
        self.assertEqual((rl.type_code, rl.qty, rl.booking), ("KBL-1", 5, "3PC CUST-A; 2PC CUST-B"))
        self.assertEqual(PurchaseOrderLine.objects.get(type_code="KBL-1").booking, "3PC CUST-A; 2PC CUST-B")
        self.assertEqual(len(st["warnings"]), 1)
        self.assertIn("PLC-1: jumlah kolom QTY sesudah SURAT JALAN 2 ≠ datang 4", st["warnings"][0])

    def test_upload_view_preview_then_confirm(self):
        self.client.login(username="gudang", password=PASSWORD)
        with open(self.path, "rb") as f:
            r = self.client.post(reverse("receipt_upload"), {"file": f, "cutoff": "2026-10-21", "warehouse": self.gsby.pk})
        self.assertContains(r, "Hasil cek")
        self.assertEqual(PurchaseOrder.objects.count(), 0)
        token = r.context["token"]
        r = self.client.post(reverse("receipt_upload"), {"confirm": token})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(PurchaseOrder.objects.count(), 2)
        self.assertContains(self.client.get(reverse("order_list")), "NEW-TYPE-1")
        self.assertContains(self.client.get(reverse("receipt_list"), {"q": "GISS26-9"}), "KBL-1")
        from core.models import CompanySetting
        self.assertEqual(CompanySetting.get().receipt_stock_cutoff, dt.date(2026, 10, 21))
        self.assertEqual(self.client.get(reverse("upload_template")).status_code, 200)

def make_arrivals(path, rows, sj_in_header="GISS26-PL15439"):
    """File pendek 'khusus barang datang' seperti buatan gudang: format sheet ORDER, tanpa grup/NO PO."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ORDER 2026"
    ws.append([None, None, None, "ORDER – 2026", None, None, None, sj_in_header])
    ws.append([None, "NO PO", "NO", "TIPE", "QTY", "QTY", "DEL.", "SURAT JALAN", "BOOKINGAN"])
    ws.append([None, None, None, None, "ORD", "DTG", "DATE", None, None])
    for r in rows:
        ws.append(r)
    wb.save(path)


class ExcelArrivalTests(Fixtures, TestCase):
    """v1.10.100: unggah khusus barang datang — tidak membuat order, dicocokkan ke order terbuka."""

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def setUp(self):
        from .excel import import_arrivals
        self.imp = import_arrivals
        fd, self.full = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        fd, self.path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        make_del_order(self.full)
        # order terbuka sesudah impor lengkap: KBL-1 sisa 1 (pesan 4, datang 3), NEW-TYPE-1 sisa 10;
        # stok gudang pengguna: KBL-1 103, PLC-1 12
        import_workbook(self.full, self.users["gudang"], cutoff=dt.date(2026, 10, 21), dry_run=False)
        d = dt.datetime(2026, 11, 13)
        self.rows = [
            [None, None, 5, "NEW-TYPE-1", 6, None, d, None, "4PC PQ-499286; 2PC UNIPACK"],
            [None, None, 8, "KBL-1", 3, None, d, None, "utk STOCK"],          # sisa order 1 → 1 cocok, 2 tanpa order
            [None, None, 9, "PLC-1", 5, 2, d, "SJ-LAIN", None],               # QTY DTG menang atas QTY ORD
            [None, None, 1, "TANPA-TGL", 1, None, None, None, None],
        ]
        make_arrivals(self.path, self.rows)

    def tearDown(self):
        os.unlink(self.full)
        os.unlink(self.path)

    def qty(self, sku, wh):
        return StockLevel.objects.get(product__sku=sku, warehouse=wh).qty

    def test_voided_arrival_can_be_uploaded_again(self):
        """v1.10.110: tanggal batas salah → semuanya jadi riwayat; BM dibatalkan → file yang sama bisa diunggah ulang."""
        u, sj = self.users["gudang"], "GISS26-PL15439"
        st = self.imp(self.path, u, cutoff=dt.date(2026, 12, 1), default_sj=sj, dry_run=False)
        self.assertEqual((st["stock_lines"], st["history_lines"]), (0, 4))
        self.assertEqual(self.qty("KBL-1", self.gsby), 103)
        st = self.imp(self.path, u, cutoff=dt.date(2026, 10, 21), default_sj=sj, dry_run=True)
        self.assertEqual((st["stock_lines"], st["receipts_existing"]), (0, 3))      # belum dibatalkan: dilewati
        wrong = list(Receipt.objects.filter(source_key__startswith="DTG|"))
        self.assertEqual(len(wrong), 2)
        for r in wrong:
            services.void_receipt(r.pk, self.users["admin"], "Salah tanggal batas")
        self.assertFalse(Receipt.objects.filter(source_key__startswith="DTG|").exists())
        self.assertFalse(ReceiptLine.objects.filter(receipt__in=wrong, source_key__isnull=False).exists())
        self.assertEqual(PurchaseOrderLine.objects.get(type_code="NEW-TYPE-1").qty_received, 0)
        st = self.imp(self.path, u, cutoff=dt.date(2026, 10, 21), default_sj=sj, dry_run=False)
        self.assertEqual((st["stock_lines"], st["history_lines"], st["receipts_existing"]), (4, 0, 0))
        self.assertEqual((self.qty("KBL-1", self.gsby), self.qty("NEW-TYPE-1", self.gsby)), (106, 6))
        self.assertEqual(PurchaseOrderLine.objects.get(type_code="NEW-TYPE-1").qty_received, 6)
        self.assertEqual(Receipt.objects.filter(supplier_doc=sj, is_void=False).count(), 1)
        # unggahan DEL ORDER lengkap tetap menyimpan tandanya: BM yang dibatalkan tidak hidup lagi saat file diunggah ulang
        full = Receipt.objects.filter(source_key__isnull=False, is_void=False).exclude(source_key__startswith="DTG|").first()
        services.void_receipt(full.pk, self.users["admin"], "Salah input SJ")
        n = ReceiptLine.objects.count()
        import_workbook(self.full, u, cutoff=dt.date(2026, 10, 21), dry_run=False)
        self.assertEqual(ReceiptLine.objects.count(), n)
        self.assertTrue(Receipt.objects.get(pk=full.pk).source_key)

    def test_same_type_twice_in_one_delivery_both_counted(self):
        """v1.10.110: tipe sama dua baris dalam satu SJ & gudang (beda booking / kembar) → semuanya menambah stok."""
        d = dt.datetime(2026, 11, 13)
        make_arrivals(self.path, [[None, None, 1, "KBL-1", 5, None, d, None, "utk A"],
                                  [None, None, 2, "KBL-1", 3, None, d, None, "utk B"],
                                  [None, None, 3, "KBL-1", 3, None, d, None, "utk C"]])
        u, sj = self.users["gudang"], "GISS26-PL15439"
        st = self.imp(self.path, u, cutoff=dt.date(2026, 10, 21), default_sj=sj, dry_run=False)
        self.assertEqual(st["receipts_existing"], 0)
        self.assertEqual(self.qty("KBL-1", self.gsby), 114)                # 103 + 5 + 3 + 3
        st = self.imp(self.path, u, cutoff=dt.date(2026, 10, 21), default_sj=sj, dry_run=False)   # unggah ulang: tidak dobel
        self.assertEqual((st["stock_lines"], st["receipts_existing"]), (0, 3))
        self.assertEqual(self.qty("KBL-1", self.gsby), 114)

    def test_dry_run_changes_nothing(self):
        before = (PurchaseOrder.objects.count(), PurchaseOrderLine.objects.count(), ReceiptLine.objects.count())
        st = self.imp(self.path, None, cutoff=dt.date(2026, 10, 21), default_sj="GISS26-PL15439", dry_run=True)
        self.assertEqual((st["mode"], st["po_new"], st["lines_new"], st["stock_lines"]), ("arrival", 0, 0, 4))
        self.assertEqual(before, (PurchaseOrder.objects.count(), PurchaseOrderLine.objects.count(), ReceiptLine.objects.count()))
        self.assertFalse(Product.objects.filter(sku="NEW-TYPE-1").exists())
        self.assertEqual(self.qty("KBL-1", self.gsby), 103)

    def test_arrivals_match_open_orders_without_creating_orders(self):
        pos, lines = PurchaseOrder.objects.count(), PurchaseOrderLine.objects.count()
        st = self.imp(self.path, self.users["gudang"], cutoff=dt.date(2026, 10, 21), default_sj="GISS26-PL15439", dry_run=False)
        self.assertEqual((PurchaseOrder.objects.count(), PurchaseOrderLine.objects.count()), (pos, lines))   # tidak ada order baru
        self.assertEqual((st["po_new"], st["lines_new"], st["history_lines"]), (0, 0, 0))
        # NEW-TYPE-1 (1) · KBL-1 dibagi 1 cocok + 2 tanpa order (2) · PLC-1 (1) — semua ke gudang pengguna
        self.assertEqual((st["stock_lines"], st["unmatched_lines"]), (4, 2))
        self.assertEqual(self.qty("NEW-TYPE-1", self.gsby), 6)
        self.assertFalse(ReceiptLine.objects.exclude(warehouse=self.gsby).filter(receipt__source_key__startswith="DTG|").exists())
        self.assertEqual(self.qty("KBL-1", self.gsby), 106)
        self.assertEqual(self.qty("PLC-1", self.gsby), 14)                 # 12 sesudah impor lengkap + 2 (QTY DTG, bukan 5)
        new = PurchaseOrderLine.objects.get(type_code="NEW-TYPE-1")
        self.assertEqual((new.qty_received, new.status), (6, "partial"))
        kbl = PurchaseOrderLine.objects.get(type_code="KBL-1")
        self.assertEqual((kbl.qty_received, kbl.status), (4, "complete"))  # tidak melebihi pesanan
        loose = ReceiptLine.objects.filter(type_code="KBL-1", po_line__isnull=True, receipt__supplier_doc="GISS26-PL15439")
        self.assertEqual([x.qty for x in loose], [2])
        r = Receipt.objects.get(supplier_doc="GISS26-PL15439")
        self.assertEqual((r.date, r.source, r.lines.count()), (dt.date(2026, 11, 13), Receipt.EXCEL, 3))
        self.assertEqual(ReceiptLine.objects.get(type_code="NEW-TYPE-1", warehouse=self.gsby).booking,
                         "4PC PQ-499286; 2PC UNIPACK")
        self.assertTrue(Receipt.objects.filter(supplier_doc="SJ-LAIN").exists())    # SJ di baris menang atas kotak form
        warn = " | ".join(st["warnings"])
        for text in ("TANPA-TGL: DEL. DATE kosong", f"KBL-1 2 ke {self.gsby.name}: tidak ada order terbuka",
                     f"PLC-1 2 ke {self.gsby.name}: tidak ada order terbuka"):
            self.assertIn(text, warn)
        self.assertEqual(len(st["warnings"]), 3)
        self.assertEqual(sorted(x["order"].split(" · ")[1] for x in st["stock_preview"] if x["order"]),
                         ["sisa 0", "sisa 4"])
        # unggah ulang file yang sama → tidak ada yang dobel
        st2 = self.imp(self.path, None, cutoff=dt.date(2026, 10, 21), default_sj="GISS26-PL15439", dry_run=False)
        self.assertEqual((st2["stock_lines"], st2["receipts_existing"], st2["unmatched_lines"]), (0, 3, 0))
        self.assertEqual((self.qty("KBL-1", self.gsby), self.qty("NEW-TYPE-1", self.gsby)), (106, 6))
        self.assertEqual(PurchaseOrderLine.objects.get(type_code="NEW-TYPE-1").qty_received, 6)

    def test_needs_delivery_note_and_skips_what_is_already_recorded(self):
        st = self.imp(self.path, None, cutoff=dt.date(2026, 10, 21), default_sj="", dry_run=False)
        self.assertEqual(st["stock_lines"], 1)                              # hanya PLC-1 yang SJ-nya ada di baris
        self.assertIn("NEW-TYPE-1: nomor surat jalan kosong", " | ".join(st["warnings"]))
        # kedatangan yang sudah masuk lewat unggah DEL ORDER lengkap (25 Okt, GISS26-9, KBL-1 2) tidak dobel
        make_arrivals(self.path, [[None, None, 2, "KBL-1", None, 2, dt.datetime(2026, 10, 25), "GISS26-9", None],
                                  [None, None, 3, "KBL-1", 1, None, dt.datetime(2026, 10, 20), "SJ-LAMA", None]])
        st = self.imp(self.path, None, cutoff=dt.date(2026, 10, 21), default_sj="", dry_run=False)
        self.assertEqual((st["stock_lines"], st["history_lines"], st["receipts_existing"]), (0, 1, 1))   # 20 Okt ≤ batas = riwayat
        self.assertIn("sudah tercatat di Barang Masuk (25-10-2026, GISS26-9)", " | ".join(st["warnings"]))
        self.assertEqual(self.qty("KBL-1", self.gsby), 103)

    def test_upload_view_arrival_mode(self):
        self.client.login(username="gudang", password=PASSWORD)
        page = self.client.get(reverse("receipt_upload"))
        self.assertContains(page, "Khusus barang datang")
        pos = PurchaseOrder.objects.count()
        with open(self.path, "rb") as f:
            r = self.client.post(reverse("receipt_upload"), {"file": f, "cutoff": "2026-10-21", "warehouse": self.gsby.pk,
                                                             "mode": "arrival", "default_sj": " GISS26-PL15439 "})
        self.assertContains(r, "Dicocokkan ke order")
        self.assertContains(r, "tidak ada order terbuka")
        self.assertContains(r, "mode ini tidak membuat order")
        self.assertEqual(self.qty("KBL-1", self.gsby), 103)                 # baru cek, belum disimpan
        r = self.client.post(reverse("receipt_upload"), {"confirm": r.context["token"]}, follow=True)
        self.assertContains(r, "Barang datang tersimpan: 4 baris menambah stok (2 tanpa order)")
        self.assertEqual((PurchaseOrder.objects.count(), self.qty("KBL-1", self.gsby)), (pos, 106))
        self.assertTrue(Receipt.objects.filter(supplier_doc="GISS26-PL15439").exists())


class DescUploadTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_template_and_upload_replace_name_keep_sku(self):
        import io as _io

        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("product_desc_template"), {"all": "1"})
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(_io.BytesIO(r.content))
        ws = wb.active
        self.assertEqual([c.value for c in ws[1]], ["SKU", "Nama sekarang", "Kategori", "Deskripsi baru"])
        sku = self.product.sku
        for row in ws.iter_rows(min_row=2):
            if row[0].value == sku:
                row[3].value = "SIMATIC S7-300, CPU 314, official description"
        buf = _io.BytesIO(); wb.save(buf)
        up = SimpleUploadedFile("desc.xlsx", buf.getvalue())
        r = self.client.post(reverse("product_desc_upload"), {"file": up})
        self.assertContains(r, "official description")
        token = r.context["token"]
        self.client.post(reverse("product_desc_upload"), {"confirm": token})
        self.product.refresh_from_db()
        self.assertEqual(self.product.name, "SIMATIC S7-300, CPU 314, official description")
        self.assertEqual(self.product.sku, sku)

    def test_csv_siemens_style_headers(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.login(username="gudang", password=PASSWORD)
        data = f"Product;Description\n{self.product.sku.lower()};New desc A\nNOPE-1;x\n".encode()
        r = self.client.post(reverse("product_desc_upload"), {"file": SimpleUploadedFile("a.csv", data)})
        self.assertEqual(len(r.context["result"]["changes"]), 1)
        self.assertEqual(r.context["result"]["missing"], ["NOPE-1"])
