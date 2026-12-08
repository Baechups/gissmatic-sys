"""Peran Finance & menu Finance: kas per cabang, transfer, PO supplier, tagihan & pembayarannya."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import Branch
from core.permissions import can
from core.tests_base import PASSWORD, Fixtures

from . import services
from .models import Bill, CashEntry, SupplierPO


class FinanceTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.fin = User.objects.create_user(username="finance", password=PASSWORD, full_name="Fina", branch=cls.sby,
                                           super_finance=True)
        cls.fin.groups.add(Group.objects.get(name="finance"))

    def setUp(self):
        self.client.login(username="finance", password=PASSWORD)
        self.today = timezone.localdate()

    def test_finance_role_like_admin_except_users_and_audit(self):
        self.assertTrue(can(self.fin, "sales.manage"))
        self.assertTrue(can(self.fin, "stock.manage"))
        self.assertTrue(can(self.fin, "finance.manage"))
        self.assertFalse(can(self.fin, "users.manage"))
        self.assertFalse(can(self.fin, "audit.view"))
        self.assertEqual(self.client.get(reverse("user_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("audit_list")).status_code, 403)
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "Kas Besar")
        self.assertNotContains(r, "Pengguna &amp; Peran")
        self.assertNotContains(r, "Audit Log")
        # Super finance tidak terkunci cabang: daftar penjualan bisa pilih semua cabang
        self.assertFalse(self.client.get(reverse("sale_list")).context.get("branch_locked"))
        # Sales tidak punya menu Finance
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("cash_book", args=["besar"])).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard")), "Kas Besar")

    def test_cash_book_entries_transfer_and_void(self):
        url = reverse("cash_add", args=["besar"])
        self.client.post(url, {"branch": self.sby.pk, "direction": "in", "date": self.today, "amount": "5000000",
                               "description": "Setoran modal", "category": "modal"})
        self.client.post(url, {"branch": self.sby.pk, "direction": "out", "date": self.today, "amount": "750000",
                               "description": "Bensin", "category": "transport"})
        self.client.post(url, {"branch": self.jkt.pk, "direction": "in", "date": self.today, "amount": "100",
                               "description": "JKT", "category": "lain"})
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("4250000"))
        self.assertEqual(services.balance(self.jkt, "besar"), Decimal("100"))
        # isi kas kecil
        self.client.post(reverse("cash_transfer", args=["besar"]), {"branch": self.sby.pk, "date": self.today, "amount": "1000000"})
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("3250000"))
        self.assertEqual(services.balance(self.sby, "kecil"), Decimal("1000000"))
        r = self.client.get(reverse("cash_book", args=["kecil"]), {"branch": self.sby.pk})
        self.assertContains(r, "Isi Kas Kecil SBY")
        # batal transfer → keduanya batal
        out = CashEntry.objects.get(book="besar", category="transfer")
        self.client.post(reverse("cash_void", args=[out.pk]), {"reason": "salah input"})
        self.assertEqual(services.balance(self.sby, "kecil"), Decimal("0"))
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("4250000"))
        # export excel
        r = self.client.get(reverse("cash_book", args=["besar"]), {"branch": self.sby.pk, "export": "xlsx"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheet", r["Content-Type"])

    def _po(self, **extra):
        data = {"branch": self.sby.pk, "date": self.today, "supplier": "GISS", "supplier_attn": "", "supplier_address": "",
                "delivery_to": "", "payment_term": "30 hari", "delivery_term": "", "tax_enabled": "on", "tax_rate": "11",
                "notes": "", "signer_name": "Fina", "signer_title": "Finance",
                "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-type_code": "plc-1", "lines-0-description": "", "lines-0-qty": "4", "lines-0-uom": "PC",
                "lines-0-unit_price": "500000", "lines-1-type_code": "X-99", "lines-1-description": "Barang lain",
                "lines-1-qty": "1", "lines-1-uom": "PC", "lines-1-unit_price": "100000", **extra}
        r = self.client.post(reverse("supplier_po_create"), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["header"].errors)
        return SupplierPO.objects.latest("id")

    def test_supplier_po_numbering_totals_and_stock_value(self):
        po = self._po()
        self.assertEqual(po.number, f"GIS{self.today:%d%m%Y}-SBY-001")  # v1.10.36
        self.assertEqual((po.subtotal, po.tax_amount, po.total), (Decimal("2100000"), Decimal("231000"), Decimal("2331000")))
        line = po.lines.first()
        self.assertEqual((line.product, line.description), (self.product, "PLC Uji"))
        self.assertContains(self.client.get(reverse("supplier_po_detail", args=[po.pk])), "Purchase Order")
        # nilai stok: PLC 10 pcs × 500.000; kabel belum ada harga beli
        r = self.client.get(reverse("finance_stock"))
        self.assertEqual(r.context["total"], Decimal("5000000"))
        self.assertEqual(r.context["no_price"], 1)
        self.assertContains(self.client.get(reverse("finance_purchase")), po.number)

    def test_bill_partial_payment_creates_cash_out_and_void(self):
        po = self._po()
        r = self.client.post(reverse("bill_create"), {"kind": "supplier", "branch": self.sby.pk, "vendor": "GISS",
                                                      "number": "INV-1", "date": self.today,
                                                      "due_date": self.today + dt.timedelta(days=2),
                                                      "amount": "2331000", "po": po.pk, "category": "", "notes": ""})
        b = Bill.objects.get()
        self.assertRedirects(r, reverse("bill_detail", args=[b.pk]))
        self.assertEqual(self.client.get(reverse("dashboard")).context["finance_due"], 1)
        self.client.post(reverse("bill_detail", args=[b.pk]), {"date": self.today, "amount": "1000000", "book": "besar"})
        b.refresh_from_db()
        self.assertEqual((b.amount_paid, b.status), (Decimal("1000000"), Bill.PARTIAL))
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("-1000000"))
        # melebihi sisa ditolak
        r = self.client.post(reverse("bill_detail", args=[b.pk]), {"date": self.today, "amount": "9999999", "book": "besar"})
        self.assertContains(r, "melebihi sisa")
        # PO tidak bisa dibatalkan selama ada tagihan
        self.client.post(reverse("supplier_po_cancel", args=[po.pk]))
        self.assertFalse(SupplierPO.objects.get().is_cancelled)
        # kas keluar dari tagihan tidak bisa dibatalkan langsung dari buku kas
        e = CashEntry.objects.get()
        with self.assertRaises(Exception):
            services.void_cash(self.fin, e.pk, "x")
        # batal pembayaran → kas ikut batal
        p = b.payments.get()
        self.client.post(reverse("bill_payment_void", args=[p.pk]))
        b.refresh_from_db()
        self.assertEqual(b.amount_paid, Decimal("0"))
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("0"))

    def test_routine_bill_and_sales_overview(self):
        self.client.post(reverse("bill_create"), {"kind": "rutin", "branch": self.jkt.pk, "vendor": "PLN", "category": "listrik",
                                                  "number": "Okt 2026", "date": self.today, "due_date": self.today,
                                                  "amount": "1850000", "notes": ""})
        b = Bill.objects.get()
        self.assertIsNone(b.po)
        self.client.post(reverse("bill_detail", args=[b.pk]), {"date": self.today, "amount": "1850000", "book": "kecil"})
        b.refresh_from_db()
        self.assertEqual(b.status, Bill.PAID)
        self.assertEqual(CashEntry.objects.get().category, "tagihan_rutin")
        self.assertEqual(services.balance(self.jkt, "kecil"), Decimal("-1850000"))
        self.assertEqual(self.client.get(reverse("finance_sales")).status_code, 200)
        self.assertEqual(self.client.get(reverse("bill_list"), {"status": "paid"}).context["page"].paginator.count, 1)

    def test_finance_without_super_only_sees_own_branch(self):
        fin_jkt = User.objects.create_user(username="finjkt", password=PASSWORD, branch=self.jkt)
        fin_jkt.groups.add(Group.objects.get(name="finance"))
        po = self._po()   # PO cabang SBY (dibuat Super finance)
        services.add_cash(self.fin, {"branch": self.sby, "book": "besar", "date": self.today, "description": "SBY",
                                     "amount_in": 500})
        sby_bill = services.create_bill(self.fin, {"kind": "rutin", "branch": self.sby, "vendor": "PLN SBY",
                                                   "date": self.today, "due_date": self.today, "amount": 10})
        self.client.login(username="finjkt", password=PASSWORD)
        self.assertTrue(self.client.get(reverse("sale_list")).context["branch_locked"])
        # kas: walau minta cabang SBY, yang tampil tetap JKT
        r = self.client.get(reverse("cash_book", args=["besar"]), {"branch": self.sby.pk})
        self.assertEqual(r.context["branch"], self.jkt)
        self.assertEqual(list(r.context["branches"]), [self.jkt])
        # catat kas ke SBY lewat POST → tetap masuk JKT
        self.client.post(reverse("cash_add", args=["besar"]), {"branch": self.sby.pk, "direction": "in", "date": self.today,
                                                                "amount": "100", "description": "x", "category": "lain"})
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("500"))
        self.assertEqual(services.balance(self.jkt, "besar"), Decimal("100"))
        # PO supplier terbuka untuk semua cabang (v1.10.39); tagihan cabang lain tetap 403
        self.assertContains(self.client.get(reverse("finance_purchase")), po.number)
        self.assertEqual(self.client.get(reverse("supplier_po_detail", args=[po.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("bill_detail", args=[sby_bill.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("bill_list"), {"status": "all"}).context["page"].paginator.count, 0)
        self.assertEqual(self.client.get(reverse("dashboard")).context["finance_due"], 0)
        rows = self.client.get(reverse("finance_sales")).context["rows"]
        self.assertEqual([r["branch"] for r in rows], [self.jkt])
        # stok SBY tidak dihitung untuk Finance JKT
        self.assertEqual(self.client.get(reverse("finance_stock")).context["n_rows"], 0)
        # Super finance (self.fin) melihat semua cabang
        self.client.login(username="finance", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("bill_list"), {"status": "all"}).context["page"].paginator.count, 1)


class POFormatTests(Fixtures, TestCase):
    """v1.10.32: format PO supplier seperti contoh PO lama."""

    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.fin = User.objects.create_user(username="finance", password=PASSWORD, full_name="Dewi", branch=cls.sby,
                                           super_finance=True)
        cls.fin.groups.add(Group.objects.get(name="finance"))

    def setUp(self):
        self.today = timezone.localdate()
        self.client.login(username="finance", password=PASSWORD)

    def _data(self, **extra):
        return {"branch": self.sby.pk, "date": self.today, "supplier": "PT. Supplier Contoh", "supplier_attn": "Bpk Hadi",
                "supplier_phone": "021-5550102", "supplier_fax": "021-5550101", "franco": "Gudang Utama",
                "delivery_term": "Barang Ready", "payment_term": "1 month", "price_mode": "excl", "tax_rate": "11",
                "delivery_to": "Jl. Uji Kirim 12, Mangga Dua Selatan",
                "note_box": "Identitas faktur pajak:\nNPWP : 01.234.567.8-901.000", "signer_name": "Dewi", "notes": "",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-type_code": "6ES7241-1CH30-1XB0", "lines-0-description": "", "lines-0-qty": "2",
                "lines-0-uom": "PC", "lines-0-unit_price": "1200000", **extra}

    def _post(self, **extra):
        r = self.client.post(reverse("supplier_po_create"), self._data(**extra))
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["header"].errors)
        return SupplierPO.objects.latest("id")

    def test_excl_tax_totals_number_and_document(self):
        po = self._post()
        self.assertEqual(po.number, f"GIS{self.today:%d%m%Y}-SBY-001")
        self.assertEqual((po.subtotal, po.tax_amount, po.total), (Decimal("2400000"), Decimal("264000"), Decimal("2664000")))
        r = self.client.get(reverse("supplier_po_detail", args=[po.pk]))
        for text in ("To", "PT. Supplier Contoh", "021-5550101", "Franco Gudang Utama", "Barang Ready", "Term of Payment",
                     "Mangga Dua Selatan", "NOTE TERBARU", "01.234.567.8-901.000", "Grand Total", "2,664,000.00", "Dewi"):
            self.assertContains(r, text)
        # v1.10.37: urutan per supplier + tanggal + cabang
        base = f"GIS{self.today:%d%m%Y}-SBY"
        po2 = self._post()
        self.assertEqual(po2.number, base + "-002")
        po3 = self._post(number=po.number)                 # nomor berpola otomatis yang ikut terkirim → tetap diurutkan
        self.assertEqual(po3.number, base + "-003")
        b1 = self._post(supplier="PT Supplier B")          # supplier lain → mulai 001 lagi
        b2 = self._post(supplier="  pt supplier   b ")     # nama sama (beda spasi/huruf) = supplier yang sama
        self.assertEqual((b1.number, b2.number), (base + "-001", base + "-002"))
        self.assertEqual(self._post().number, base + "-004")
        y = self.today - dt.timedelta(days=1)
        self.assertEqual(self._post(date=y).number, f"GIS{y:%d%m%Y}-SBY-001")                        # tanggal lain
        # nomor ketik sendiri dipakai; kembar untuk supplier yang sama ditolak, untuk supplier lain boleh
        self.assertEqual(self._post(number="PO-KHUSUS-1").number, "PO-KHUSUS-1")
        n = SupplierPO.objects.count()
        r = self.client.post(reverse("supplier_po_create"), {**self._data(), "number": "PO-KHUSUS-1"})
        self.assertContains(r, "sudah dipakai untuk supplier")
        self.assertEqual(SupplierPO.objects.count(), n)
        self.assertEqual(self._post(number="PO-KHUSUS-1", supplier="PT Supplier B").number, "PO-KHUSUS-1")
        # ubah PO: nomor terkunci & tidak berubah walau supplier/nomor dikirim lain
        r = self.client.get(reverse("supplier_po_edit", args=[po2.pk]))
        self.assertTrue(r.context["header"].fields["number"].disabled)
        # isian awal form ubah bisa langsung disimpan apa adanya (harga tanpa desimal — bug lama "0 angka desimal")
        f0 = r.context["lines"].forms[0]
        self.assertEqual(str(f0.initial["unit_price"]), "1200000")
        r2 = self.client.post(reverse("supplier_po_edit", args=[po2.pk]), {
            **self._data(), "lines-INITIAL_FORMS": "1", "lines-0-unit_price": str(f0.initial["unit_price"]),
            "lines-0-qty": str(f0.initial["qty"]), "lines-0-type_code": f0.initial["type_code"]})
        self.assertEqual(r2.status_code, 302)
        r = self.client.post(reverse("supplier_po_edit", args=[po2.pk]), {**self._data(), "number": "GANTI-1",
                                                                           "supplier": "PT Supplier C",
                                                                           "lines-INITIAL_FORMS": "1"})
        self.assertEqual(r.status_code, 302)
        po2.refresh_from_db()
        self.assertEqual((po2.number, po2.supplier), (base + "-002", "PT Supplier C"))
        self.assertEqual(str(po2), base + "-002 · PT Supplier C")

    def test_incl_tax_and_none(self):
        po = self._post(price_mode="incl", **{"lines-0-unit_price": "1110000"})
        self.assertEqual((po.subtotal, po.tax_amount, po.total), (Decimal("2000000"), Decimal("220000"), Decimal("2220000")))
        self.assertTrue(po.price_includes_tax)
        po = self._post(price_mode="none", tax_rate="")
        self.assertEqual((po.tax_enabled, po.tax_amount, po.total), (False, Decimal("0"), Decimal("2400000")))
        self.assertNotContains(self.client.get(reverse("supplier_po_detail", args=[po.pk])), "Grand Total")

    def test_note_box_carries_over_and_form_defaults(self):
        from core.models import CompanySetting
        co = CompanySetting.get()
        co.address = "Jl. Perusahaan 1"
        co.save()
        r = self.client.get(reverse("supplier_po_create"))
        init = r.context["header"].initial               # PO pertama: catatan kosong, alamat kirim = alamat perusahaan
        self.assertEqual((init["note_box"], init["delivery_to"], init["franco"]), ("", "Jl. Perusahaan 1", co.quotation_city))
        self.assertNotIn("delivery_choice", r.context["header"].fields)
        self.assertNotIn("addresses", r.context["po_js"])
        self._post(note_box="Catatan baru\nNama : PT Uji")
        r = self.client.get(reverse("supplier_po_create"))
        self.assertEqual(r.context["header"].initial["note_box"], "Catatan baru\nNama : PT Uji")
        self.assertEqual(r.context["header"].initial["number"], "")                 # dibuat otomatis saat disimpan
        self.assertEqual(r.context["header"].fields["number"].widget.attrs["placeholder"], "Otomatis saat disimpan")
        self.assertEqual(r.context["po_js"]["contacts"]["PT. Supplier Contoh"]["fax"], "021-5550101")
        self.assertEqual(services.note_rows("Judul\nNPWP : 01.2"), [(None, "Judul"), ("NPWP", "01.2")])

    def test_manual_number_kept_on_edit(self):
        po = self._post(number="GIS01012026-JKT")
        self.assertEqual(po.number, "GIS01012026-JKT")

    def test_pdf(self):
        po = self._post()
        r = self.client.get(reverse("supplier_po_pdf", args=[po.pk]))
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))


class POApprovalTests(Fixtures, TestCase):
    """v1.10.32: marketing membuat PO → Finance (Ce Dewi) menyetujui → PDF bisa diunduh, tanda tangan yang menyetujui."""

    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.dewi = User.objects.create_user(username="dewi", password=PASSWORD, full_name="Dewi", branch=cls.sby,
                                            signature_data="data:image/png;base64,TTD")
        cls.dewi.groups.add(Group.objects.get(name="finance"))
        cls.fin_jkt = User.objects.create_user(username="finjkt", password=PASSWORD, full_name="Fin JKT", branch=cls.jkt)
        cls.fin_jkt.groups.add(Group.objects.get(name="finance"))
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, full_name="Sales JKT", branch=cls.jkt)
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))

    def setUp(self):
        self.today = timezone.localdate()

    def _create_as_sales(self, **extra):
        self.client.login(username="sales", password=PASSWORD)
        data = {"branch": self.sby.pk, "date": self.today, "supplier": "PT. Supplier Contoh", "price_mode": "excl",
                "tax_rate": "11", "franco": "Gudang", "delivery_to": "Alamat kirim", "note_box": "Catatan",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000", "lines-0-type_code": "PLC-1", "lines-0-description": "",
                "lines-0-qty": "2", "lines-0-uom": "PC", "lines-0-unit_price": "1000000", **extra}
        r = self.client.post(reverse("supplier_po_create"), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["header"].errors)
        return SupplierPO.objects.latest("id"), data

    def test_sales_creates_waiting_pdf_locked_then_dewi_approves(self):
        from core.models import Notification
        # Sales melihat menu Pembelian, tanpa hutang supplier
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("finance_purchase"))
        self.assertContains(r, "PO Supplier")
        self.assertNotContains(r, "Hutang per supplier")
        self.assertContains(self.client.get(reverse("dashboard")), reverse("supplier_po_create"))
        po, _ = self._create_as_sales()
        self.assertEqual((po.approval_status, po.signature_data), (SupplierPO.WAITING, ""))
        # PDF terkunci
        r = self.client.get(reverse("supplier_po_pdf", args=[po.pk]))
        self.assertRedirects(r, reverse("supplier_po_detail", args=[po.pk]))
        r = self.client.get(reverse("supplier_po_detail", args=[po.pk]))
        self.assertContains(r, "NOT YET APPROVED")
        self.assertNotContains(r, reverse("supplier_po_pdf", args=[po.pk]))
        # Sales tidak bisa menyetujui
        self.assertEqual(self.client.post(reverse("supplier_po_approve", args=[po.pk])).status_code, 403)
        # semua pemberi approval dapat notifikasi (PO terbuka untuk semua cabang, v1.10.39)
        self.assertTrue(Notification.objects.filter(user=self.dewi, kind="po", object_id=po.pk).exists())
        self.assertTrue(Notification.objects.filter(user=self.fin_jkt, kind="po", object_id=po.pk).exists())
        self.client.login(username="dewi", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("dashboard")).context["po_waiting"], 1)
        self.assertContains(self.client.get(reverse("supplier_po_detail", args=[po.pk])), "Setujui PO")
        self.client.post(reverse("supplier_po_approve", args=[po.pk]))
        po.refresh_from_db()
        self.assertEqual((po.approval_status, po.approved_by, po.signer_name, po.signature_data),
                         (SupplierPO.APPROVED, self.dewi, "Dewi", "data:image/png;base64,TTD"))
        self.assertTrue(Notification.objects.filter(user=self.users["sales"], kind="po", title__contains="disetujui").exists())
        # Sales sekarang bisa membuka tombol PDF; Finance bisa jadikan tagihan
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("supplier_po_detail", args=[po.pk])), reverse("supplier_po_pdf", args=[po.pk]))
        from finance.forms import BillForm
        self.assertIn(po, BillForm().fields["po"].queryset)

    def test_reject_needs_reason_and_edit_resubmits(self):
        po, data = self._create_as_sales()
        self.client.login(username="dewi", password=PASSWORD)
        self.client.post(reverse("supplier_po_reject", args=[po.pk]), {"reason": ""})
        po.refresh_from_db()
        self.assertEqual(po.approval_status, SupplierPO.WAITING)
        self.client.post(reverse("supplier_po_reject", args=[po.pk]), {"reason": "harga belum sesuai"})
        po.refresh_from_db()
        self.assertEqual((po.approval_status, po.reject_reason), (SupplierPO.REJECTED, "harga belum sesuai"))
        from finance.forms import BillForm
        self.assertNotIn(po, BillForm().fields["po"].queryset)
        # Sales memperbaiki → menunggu approval lagi
        self.client.login(username="sales", password=PASSWORD)
        self.client.post(reverse("supplier_po_edit", args=[po.pk]), {**data, "lines-0-unit_price": "900000"})
        po.refresh_from_db()
        self.assertEqual((po.approval_status, po.reject_reason, po.subtotal), (SupplierPO.WAITING, "", Decimal("1800000")))
        # PO disetujui lalu diubah sales → menunggu lagi, tanda tangan dihapus
        services.approve_po(self.dewi, po.pk)
        self.client.post(reverse("supplier_po_edit", args=[po.pk]), data)
        po.refresh_from_db()
        self.assertEqual((po.approval_status, po.signature_data), (SupplierPO.WAITING, ""))

    def test_all_branches_and_self_approve(self):
        """v1.10.39: PO supplier terbuka untuk semua cabang — lihat, buat/ubah, setujui PO cabang lain."""
        po, data = self._create_as_sales()                       # PO cabang SBY
        self.client.login(username="salesjkt", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("supplier_po_detail", args=[po.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse("finance_purchase")), po.number)
        r = self.client.get(reverse("supplier_po_create"))
        self.assertEqual({b.code for b in r.context["header"].fields["branch"].queryset}, {"JKT"})    # cabang pembuat
        n = SupplierPO.objects.count()
        r = self.client.post(reverse("supplier_po_create"), {**data, "branch": self.sby.pk})       # cabang lain ditolak
        self.assertEqual((r.status_code, SupplierPO.objects.count()), (200, n))
        self.client.post(reverse("supplier_po_create"), {**data, "branch": self.jkt.pk})
        pj = SupplierPO.objects.latest("id")
        self.assertEqual((pj.branch.code, pj.number), ("JKT", f"GIS{self.today:%d%m%Y}-JKT-001"))
        self.assertEqual(services.save_po(self.sales_jkt, {**{k: v for k, v in pj.__dict__.items() if k in (
            "date", "supplier", "tax_enabled", "tax_rate", "price_includes_tax", "note_box")}, "branch": self.sby, "number": ""},
            [{"type_code": "X", "description": "", "qty": 1, "uom": "PC", "unit_price": 1}]).branch.code, "JKT")
        r = self.client.post(reverse("supplier_po_edit", args=[po.pk]), {**data, "lines-INITIAL_FORMS": "1", "supplier": "PT Ubah JKT"})
        self.assertEqual(r.status_code, 302)                     # Sales JKT boleh mengubah PO SBY
        # Finance JKT (bukan Super finance) menyetujui PO SBY + mendapat notifikasi
        from core.models import Notification
        self.assertTrue(Notification.objects.filter(user=self.fin_jkt, kind="po").exists())
        self.client.login(username="finjkt", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("dashboard")).context["po_waiting"] + 0, SupplierPO.objects.filter(approval_status=SupplierPO.WAITING).count())
        self.client.post(reverse("supplier_po_approve", args=[po.pk]))
        po.refresh_from_db()
        self.assertEqual((po.approval_status, po.approved_by), (SupplierPO.APPROVED, self.fin_jkt))
        # PO dibuat pemberi approval sendiri → langsung disetujui dengan namanya
        self.client.login(username="dewi", password=PASSWORD)
        self.assertTrue(self.client.get(reverse("supplier_po_create")).context["self_approve"])

    def test_internal_note_not_printed_and_gudang_view_only(self):
        """v1.10.35: catatan internal tidak dicetak di PO. v1.10.39: Gudang boleh membuat/mengubah PO, tidak menyetujui."""
        from django.template.loader import render_to_string

        from finance.views import _po_doc
        po, data = self._create_as_sales(notes="Harga nego via telp, rahasia internal")
        services.approve_po(self.dewi, po.pk)
        po.refresh_from_db()
        self.assertNotIn("rahasia internal", render_to_string("finance/po_document.html", _po_doc(po, for_pdf=True)))
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("supplier_po_detail", args=[po.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Catatan internal")
        self.assertContains(r, "rahasia internal", count=1)          # hanya di kotak catatan, tidak di dokumen
        self.assertContains(r, reverse("supplier_po_edit", args=[po.pk]))
        self.assertContains(r, reverse("supplier_po_pdf", args=[po.pk]))
        self.assertNotContains(r, "Setujui PO")
        r = self.client.get(reverse("finance_purchase"))
        self.assertContains(r, po.number)
        self.assertContains(r, reverse("supplier_po_create"))
        self.assertEqual(self.client.post(reverse("supplier_po_approve", args=[po.pk])).status_code, 403)
        # Gudang membuat PO → menunggu approval Finance
        r = self.client.post(reverse("supplier_po_create"), {**data, "notes": ""})
        self.assertEqual(r.status_code, 302)
        g = SupplierPO.objects.latest("id")
        self.assertEqual((g.created_by.username, g.approval_status), ("gudang", SupplierPO.WAITING))

    def test_approvers_finance_admin_owner_not_sales_gudang(self):
        """v1.10.39: Sales & Gudang hanya membuat PO; yang menyetujui Finance, Admin, Owner."""
        for name in ("sales", "gudang"):
            self.assertFalse(services.can_approve(self.users[name]))
        for name in ("owner", "admin"):
            self.assertTrue(services.can_approve(self.users[name]))
            po, _ = self._create_as_sales()
            self.client.login(username=name, password=PASSWORD)
            self.assertContains(self.client.get(reverse("supplier_po_detail", args=[po.pk])), "Setujui PO")
            self.client.post(reverse("supplier_po_approve", args=[po.pk]))
            po.refresh_from_db()
            self.assertEqual((po.approval_status, po.approved_by), (SupplierPO.APPROVED, self.users[name]))
            self.assertTrue(self.client.get(reverse("supplier_po_create")).context["self_approve"])
        self.assertEqual({u.username for u in services.approvers(po)} >= {"dewi", "finjkt", "owner", "admin"}, True)



class POConcurrencyTests(Fixtures, TransactionTestCase):
    """v1.10.37: PO supplier yang disimpan bersamaan tidak mendapat nomor kembar (supplier, tanggal, cabang sama)."""

    def setUp(self):
        self.make_world()
        self.fin = User.objects.create_user(username="finance", password=PASSWORD, full_name="Dewi", branch=self.sby)
        self.fin.groups.add(Group.objects.get(name="finance"))

    def test_parallel_saves_unique_numbers(self):
        import threading

        from django.db import connection
        today = timezone.localdate()
        header = {"branch": self.sby, "date": today, "supplier": "PT Paralel", "tax_enabled": True,
                  "tax_rate": Decimal("11"), "price_includes_tax": False, "note_box": "", "number": ""}
        lines = [{"type_code": "PLC-1", "description": "", "qty": Decimal("1"), "uom": "PC", "unit_price": Decimal("1000")}]
        barrier, results, errors = threading.Barrier(5), [], []

        def run():
            try:
                barrier.wait()
                results.append(services.save_po(self.fin, dict(header), lines).number)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                connection.close()
        threads = [threading.Thread(target=run) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [f"GIS{today:%d%m%Y}-SBY-{i:03d}" for i in range(1, 6)])


class POBillBranchTests(Fixtures, TestCase):
    """Tagihan dari PO supplier dicatat di cabang PO itu sendiri (tanpa aturan cabang pembayar)."""

    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.dewi = User.objects.create_user(username="dewi", password=PASSWORD, full_name="Dewi", branch=cls.sby)
        cls.dewi.groups.add(Group.objects.get(name="finance"))
        cls.fin_jkt = User.objects.create_user(username="finjkt", password=PASSWORD, full_name="Fin JKT", branch=cls.jkt)
        cls.fin_jkt.groups.add(Group.objects.get(name="finance"))

    def setUp(self):
        self.today = timezone.localdate()
        self.po = services.save_po(self.fin_jkt, {
            "branch": self.jkt, "date": self.today, "supplier": "GISS", "tax_enabled": True, "tax_rate": Decimal("11"),
            "price_includes_tax": False, "note_box": "", "number": ""},
            [{"type_code": "PLC-1", "description": "", "qty": Decimal("2"), "uom": "PC", "unit_price": Decimal("500000")}])

    def test_bill_from_po_uses_po_branch(self):
        self.assertTrue(self.po.is_approved)
        self.assertEqual(self.po.branch, self.jkt)
        self.client.login(username="finjkt", password=PASSWORD)        # Finance cabang PO (bukan Super finance)
        self.assertContains(self.client.get(reverse("supplier_po_detail", args=[self.po.pk])), "Jadikan tagihan")
        r = self.client.get(reverse("bill_create"), {"po": self.po.pk})
        self.assertEqual(r.context["form"].initial["branch"], self.jkt.pk)
        r = self.client.post(reverse("bill_create"), {
            "kind": "supplier", "branch": self.jkt.pk, "vendor": "GISS", "number": "INV-J1", "date": self.today,
            "due_date": self.today + dt.timedelta(days=30), "amount": str(int(self.po.total)), "po": self.po.pk,
            "category": "", "notes": ""})
        b = Bill.objects.get(po=self.po)
        self.assertEqual(b.branch, self.jkt)
        self.client.post(reverse("bill_detail", args=[b.pk]), {"date": self.today, "amount": "100000", "book": "besar"})
        self.assertEqual(services.balance(self.jkt, "besar"), Decimal("-100000"))     # dibayar dari kas cabang PO
        self.assertEqual(services.balance(self.sby, "besar"), Decimal("0"))
        # dipaksa ke cabang lain lewat service → tetap cabang PO
        b2 = services.create_bill(self.dewi, {"kind": "supplier", "branch": self.sby, "vendor": "GISS", "date": self.today,
                                               "due_date": self.today, "amount": 10, "po": self.po})
        self.assertEqual(b2.branch, self.jkt)

    def test_finance_other_branch_cannot_make_po_bill(self):
        self.client.login(username="dewi", password=PASSWORD)          # Finance cabang lain (bukan Super finance)
        self.assertNotContains(self.client.get(reverse("supplier_po_detail", args=[self.po.pk])), "Jadikan tagihan")
        r = self.client.get(reverse("bill_create"), {"po": self.po.pk})
        self.assertNotIn("po", r.context["form"].initial)
        self.assertEqual(list(r.context["form"].fields["po"].queryset), [])
