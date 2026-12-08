"""Uji skenario bisnis ujung-ke-ujung (v1.10.29): alur nyata yang melintasi banyak modul sekaligus.

Setiap skenario diakhiri pemeriksaan konsistensi:
- buku stok: jumlah semua pergerakan stok per barang+gudang == stok tercatat (StockLevel);
- tagihan: dibayar + sisa == total, status bayar sesuai sisa;
- halaman utama yang terkait tetap terbuka (200) untuk peran yang berhak.
"""
import datetime as dt
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.db.models import Sum
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.exceptions import BusinessError
from core.models import AuditLog, Branch
from core.tests_base import PASSWORD, Fixtures
from inventory.models import Product, StockLevel, StockMovement
from sales.models import Sale


def level(p, wh):
    return StockLevel.objects.get(product=p, warehouse=wh).qty


class E2EMixin(Fixtures):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, full_name="Sales JKT", branch=cls.jkt)
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))
        cls.gudang_jkt = User.objects.create_user(username="gudangjkt", password=PASSWORD, full_name="Gudang JKT", branch=cls.jkt)
        cls.gudang_jkt.groups.add(Group.objects.get(name="gudang"))
        cls.fin = User.objects.create_user(username="fin", password=PASSWORD, full_name="Finance", branch=cls.sby)
        cls.fin.groups.add(Group.objects.get(name="finance"))

    # ---------------------------------------------------------------- pemeriksaan konsistensi
    def assert_ledger(self):
        """Stok tercatat setiap barang+gudang harus sama dengan jumlah semua pergerakannya."""
        moves = {(m["product_id"], m["warehouse_id"]): m["s"] for m in
                 StockMovement.objects.values("product_id", "warehouse_id").annotate(s=Sum("qty_change"))}
        for lv in StockLevel.objects.all():
            self.assertEqual(lv.qty, moves.get((lv.product_id, lv.warehouse_id), D("0")),
                             f"buku stok tidak cocok: {lv.product.sku} @ {lv.warehouse.code}")

    def assert_money(self, sale):
        sale.refresh_from_db()
        self.assertEqual(sale.amount_paid + sale.balance_due, sale.total, f"{sale.number}: dibayar + sisa ≠ total")
        expected = Sale.PAID if sale.balance_due <= 0 else (Sale.UNPAID if sale.amount_paid == 0 else Sale.PARTIAL)
        self.assertEqual(sale.payment_status, expected, f"{sale.number}: status bayar tidak sesuai sisa")

    def pages_ok(self, username, *urls):
        self.client.login(username=username, password=PASSWORD)
        for u in urls:
            r = self.client.get(u)
            self.assertEqual(r.status_code, 200, f"{username} {u} → {r.status_code}")

    def ship(self, sale, qtys, user=None):
        from delivery.services import create_delivery
        lines = [{"sale_line": sale.lines.get(product=p), "qty": D(q), "serial_numbers": ""} for p, q in qtys]
        return create_delivery(user or self.users["gudang"], sale.pk, {"date": timezone.localdate()}, lines)[0]


class FullSalesLifecycleTests(E2EMixin, TestCase):
    """Penawaran → penjualan → konfirmasi → kirim bertahap → invoice → bayar sebagian → retur → lunas → batal retur."""

    def test_quotation_to_paid_with_partial_delivery_and_return(self):
        from delivery.services import delivery_status
        from invoicing.services import create_invoice
        from quotations import services as qs
        from returns import services as rs
        from returns.models import SaleReturn, SaleReturnLine
        from sales import services as ss
        sales, today = self.users["sales"], timezone.localdate()

        # 1. Penawaran 2 barang (harga khusus)
        hdr = {"date": today, "customer": self.customer, "customer_name": self.customer.name, "attn": "Ibu Rina",
               "phone": "", "email": "", "location": "SBY", "lamp": "-", "subject": "Penawaran", "brand": "SIEMENS",
               "intro": "", "price_term": "netto", "payment_term": "30 hari", "payment_note": "", "delivery_term": "Ready",
               "extra_terms": "", "validity": "7 hari", "closing": "", "show_grand_total": True, "city": "Surabaya",
               "signer_name": "Sales", "signer_title": "Sales"}
        q, _ = qs.save_quotation(sales, hdr, [
            {"product": self.product, "type_code": "PLC-1", "description": "PLC", "qty": D("4"), "uom": "PC",
             "unit_price": D("1500000"), "stock_note": "READY"},
            {"product": self.product2, "type_code": "KBL-1", "description": "Kabel", "qty": D("50"), "uom": "M",
             "unit_price": D("20000"), "stock_note": "READY"}])
        self.assertEqual(q.subtotal, D("7000000"))

        # 2. Jadikan penjualan → harga ikut penawaran, nomor pesanan memakai kode marketing
        sale, skipped, created = qs.convert_to_sale(q.pk, sales, self.gsby)
        self.assertTrue(created); self.assertEqual(skipped, [])
        self.assertEqual(sale.lines.get(product=self.product).unit_price, D("1500000"))
        self.assertEqual(level(self.product, self.gsby), D("10"))          # draft belum memotong stok
        ss.set_po_info(sale.pk, sales, "PO-RINA-01", today)
        ss.confirm_sale(sale.pk, sales)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.CONFIRMED)
        self.assertEqual((level(self.product, self.gsby), level(self.product2, self.gsby)), (D("6"), D("50")))
        self.assertEqual(sale.total, D("7000000"))
        self.assert_ledger()

        # 3. Kirim bertahap: SJ-1 sebagian, SJ-2 sisanya; stok tidak dipotong lagi
        self.assertEqual(delivery_status(sale), "pending")
        d1 = self.ship(sale, [(self.product, "2"), (self.product2, "50")])
        self.assertEqual(delivery_status(sale), "partial")
        with self.assertRaises(BusinessError):                             # tidak boleh kirim melebihi pesanan
            self.ship(sale, [(self.product, "3")])
        d2 = self.ship(sale, [(self.product, "2")])
        self.assertNotEqual(d1.number, d2.number)
        self.assertEqual(level(self.product, self.gsby), D("6"))
        self.assertEqual(delivery_status(sale), "done")
        with self.assertRaises(BusinessError):                             # sudah terkirim semua
            self.ship(sale, [(self.product, "1")])

        # 4. Invoice per surat jalan (v1.10.61): nomor pesanan ≠ SJ ≠ invoice; 1 SJ tidak bisa dua kali
        inv, _ = create_invoice(sale.pk, self.users["admin"], today, tax_enabled=False, delivery_id=d1.pk)
        self.assertEqual(len({sale.number, d1.number, inv.number}), 3)
        again, created2 = create_invoice(sale.pk, self.users["admin"], today, tax_enabled=False, delivery_id=d1.pk)
        self.assertEqual(again.pk, inv.pk); self.assertFalse(created2)
        inv2, _ = create_invoice(sale.pk, self.users["admin"], today, tax_enabled=False, delivery_id=d2.pk)
        self.assertEqual(inv.total + inv2.total, sale.total)

        # 5. Bayar sebagian, tidak bisa lebih bayar
        ss.add_payment(sale.pk, sales, today, D("3000000"), "transfer")
        self.assert_money(sale)
        self.assertEqual(sale.payment_status, Sale.PARTIAL)
        with self.assertRaises(BusinessError):
            ss.add_payment(sale.pk, sales, today, D("9000000"), "transfer")

        # 6. Retur 1 PLC kondisi baik → potong tagihan, stok kembali
        ret = rs.create_return(self.users["gudang"], sale.pk, {"warehouse": self.gsby, "reason": "Kelebihan",
                                                              "settlement": SaleReturn.DEDUCT},
                               [{"sale_line": sale.lines.get(product=self.product), "qty": D("1"),
                                 "condition": SaleReturnLine.GOOD, "serial_numbers": ""}])
        self.assertEqual(ret.amount, D("1500000"))
        self.assertEqual(level(self.product, self.gsby), D("7"))
        self.assert_money(sale)
        self.assertEqual(sale.balance_due, D("2500000"))

        # 7. Lunasi sisa → PAID; laporan penjualan memuat transaksi ini
        ss.add_payment(sale.pk, sales, today, sale.balance_due, "transfer")
        self.assert_money(sale)
        self.assertEqual(sale.payment_status, Sale.PAID)
        from sales.reports import build_report
        self.assertEqual(build_report(today, today)["total_sales"], D("7000000"))

        # 8. Batal retur → stok berkurang lagi, tagihan kembali kurang bayar
        rs.cancel_return(self.users["admin"], ret.pk, "Salah input")
        self.assertEqual(level(self.product, self.gsby), D("6"))
        self.assert_money(sale)
        self.assertEqual(sale.payment_status, Sale.PARTIAL)
        self.assertEqual(sale.balance_due, D("1500000"))

        # 9. Konsistensi & halaman terkait
        self.assert_ledger()
        self.assertTrue(AuditLog.objects.filter(action__startswith="penjualan").exists())
        self.pages_ok("sales", reverse("sale_detail", args=[sale.pk]), reverse("quotation_detail", args=[q.pk]),
                      reverse("delivery_detail", args=[d1.pk]), reverse("invoice_detail", args=[inv.pk]),
                      reverse("receivable_list"), reverse("dashboard"))
        self.pages_ok("owner", reverse("sales_report"), reverse("return_detail", args=[ret.pk]))


class IndentAndReceiptTests(E2EMixin, TestCase):
    """Barang belum ada (indent): konfirmasi (stok tetap 0) → tab indent → PO & barang masuk → kirim (stok berkurang)."""

    def test_indent_minus_stock_until_goods_arrive(self):
        from delivery.services import indent_lines
        from purchasing import services as ps
        from sales import services as ss
        today = timezone.localdate()
        servo = Product.objects.create(sku="SV-IND", name="Servo Indent", unit="pcs", sell_price=D("8000000"))
        from inventory.services import ensure_levels
        ensure_levels(servo)
        sale, _ = ss.save_draft(self.users["sales"], {"date": today, "customer": self.customer, "warehouse": self.gsby,
                                                      "tax_enabled": False, "customer_po": "PO-IND", "notes": ""},
                                [{"product": servo, "qty": D("3"), "unit_price": D("8000000"), "discount_percent": D("0")}])
        ss.confirm_sale(sale.pk, self.users["sales"])
        self.assertEqual(level(servo, self.gsby), D("0"))                  # v1.10.40: indent tidak mengurangi stok
        waiting = [(l.sale.number, l.waiting) for l in indent_lines() if l.product_id == servo.pk]
        self.assertEqual(waiting, [(sale.number, D("3"))])
        # form SJ menandai barang indent "menunggu" (qty kirim 0); mengirim tetap boleh setelah konfirmasi di form
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("delivery_create", args=[sale.pk])), "menunggu")

        # PO ke principal, barang datang 2 dulu → masih menunggu 1
        ps.create_po(self.users["gudang"], {"supplier": "ORDER", "title": "Indent"}, [{"type_code": "SV-IND", "qty": 3}])
        ps.create_receipt(self.users["gudang"], {"date": today, "supplier": "ORDER"},
                          [{"type_code": "SV-IND", "qty": 2, "warehouse": self.gsby}])
        self.assertEqual(level(servo, self.gsby), D("2"))
        self.assertEqual([l.waiting for l in indent_lines() if l.product_id == servo.pk], [D("1")])
        self.ship(sale, [(servo, "2")])                                    # kirim sebagian yang sudah ada
        self.assertEqual(level(servo, self.gsby), D("0"))                  # stok berkurang saat SJ
        ps.create_receipt(self.users["gudang"], {"date": today, "supplier": "ORDER"},
                          [{"type_code": "SV-IND", "qty": 1, "warehouse": self.gsby}])
        self.assertEqual([l for l in indent_lines() if l.product_id == servo.pk], [])
        self.ship(sale, [(servo, "1")])
        self.assertEqual(level(servo, self.gsby), D("0"))
        sale.refresh_from_db()
        self.assertEqual(sale.total, D("24000000"))                        # 3 × 8 jt (tanpa GST)
        self.assert_ledger()
        self.pages_ok("gudang", reverse("delivery_list"), reverse("receipt_list"), reverse("product_detail", args=[servo.pk]))


class TransferAndBranchIsolationTests(E2EMixin, TestCase):
    """Transfer antar-gudang + batas cabang: Sales JKT tidak melihat data SBY dan sebaliknya."""

    def test_transfer_then_sell_in_other_branch(self):
        from inventory.services import record_opening, transfer
        from sales import services as ss
        record_opening(self.product, self.gjkt, D("5"), self.gudang_jkt)

        transfer(self.product, self.gjkt, self.gsby, D("3"), self.gudang_jkt, "PO X")      # JKT → SBY
        self.assertEqual((level(self.product, self.gjkt), level(self.product, self.gsby)), (D("2"), D("13")))
        self.assert_ledger()

        # Penjualan di JKT oleh Sales JKT
        sale_jkt, _ = ss.save_draft(self.sales_jkt, {"date": timezone.localdate(), "customer": self.customer,
                                                     "warehouse": self.gjkt, "tax_enabled": False, "customer_po": "PO-J",
                                                     "notes": ""},
                                    [{"product": self.product, "qty": D("2"), "unit_price": D("1000000"), "discount_percent": D("0")}])
        ss.confirm_sale(sale_jkt.pk, self.sales_jkt)
        self.assertEqual(sale_jkt.branch, self.jkt)
        self.assertEqual(level(self.product, self.gjkt), D("0"))

        # Batas cabang: Sales SBY tidak bisa membuka penjualan JKT; Owner bisa
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("sale_detail", args=[sale_jkt.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse("sale_list")), sale_jkt.number)
        self.client.login(username="salesjkt", password=PASSWORD)
        self.assertContains(self.client.get(reverse("sale_list")), sale_jkt.number)
        self.pages_ok("owner", reverse("sale_detail", args=[sale_jkt.pk]))
        self.assert_ledger()


class ProjectTransactionTests(E2EMixin, TestCase):
    """Transaksi Project: material + jasa, termin invoice, SJ hanya material, BAST, terpisah dari penjualan biasa."""

    def test_project_terms_delivery_and_separation(self):
        from sales import project
        from sales import services as ss
        from sales.reports import build_report
        today = timezone.localdate()
        hdr = {"customer": self.customer, "date": today, "warehouse": self.gsby, "project_title": "Upgrade PLC Line 2",
               "attn": "Bpk. Hendra", "customer_po": "PO-PRJ-9", "material_value": D("20000000"),
               "service_value": D("10000000"), "tax_enabled": True, "tax_rate": D("11")}
        lines = [{"section": "material", "code": "PLC-1", "name": "PLC Uji", "qty": D("2"), "unit": "PCS", "brand": "SIEMENS",
                  "calc_price": D("9000000")},
                 {"section": "service", "code": "", "name": "Programming", "qty": D("1"), "unit": "lot",
                  "calc_price": D("10000000")}]
        terms = [{"label": "DP 30%", "basis": "total", "percent": D("30"), "condition": "PO", "due_days": 14},
                 {"label": "Pelunasan 70%", "basis": "total", "percent": D("70"), "condition": "BAST", "due_days": 30}]
        sale, _, warnings = project.save_project(self.users["sales"], hdr, lines, terms)
        self.assertEqual(sale.kind, Sale.PROJECT)
        ss.confirm_sale(sale.pk, self.users["sales"])
        sale.refresh_from_db()
        self.assertEqual(level(self.product, self.gsby), D("8"))           # material memotong stok
        self.assertEqual(sale.total, D("33300000"))                        # (20 jt + 10 jt) + GST 11%

        # nilai baris material dibagi agar jumlahnya = nilai PO material
        mat = sum(l.line_total for l in sale.lines.all() if l.section == "material")
        self.assertEqual(mat, D("20000000"))

        # SJ: hanya material yang dikirim
        d = self.ship(sale, [(self.product, "2")])
        self.assertEqual(d.lines.count(), 1)

        # termin: invoice DP lalu pelunasan setelah BAST; jumlah termin = kontrak
        t1, t2 = sale.terms.order_by("pk")
        inv1, _ = project.invoice_term(t1.pk, self.users["admin"], today)
        project.set_bast(sale.pk, self.users["gudang"], "BAST/01/X/26", today)
        inv2, _ = project.invoice_term(t2.pk, self.users["admin"], today)
        self.assertNotEqual(inv1.number, inv2.number)
        ss.add_payment(sale.pk, self.users["sales"], today, sale.total, "transfer")
        self.assert_money(sale)
        self.assertEqual(sale.payment_status, Sale.PAID)

        # terpisah: tidak masuk laporan penjualan biasa / daftar Transaksi Penjualan
        self.assertEqual(build_report(today, today)["total_sales"], D("0"))
        self.client.login(username="owner", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("sale_list")), sale.number)
        self.pages_ok("owner", reverse("ptx_detail", args=[sale.pk]), reverse("ptx_list"))
        self.assert_ledger()


class CancellationChainTests(E2EMixin, TestCase):
    """Batal berantai: kirim → batal SJ → batal penjualan → stok kembali seperti semula; pembayaran di-void."""

    def test_void_delivery_then_cancel_sale_restores_everything(self):
        from delivery.services import void_delivery
        from sales import services as ss
        start = (level(self.product, self.gsby), level(self.product2, self.gsby))
        sale, _ = ss.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                      "warehouse": self.gsby, "tax_enabled": False, "customer_po": "PO-C",
                                                      "notes": ""},
                                [{"product": self.product, "qty": D("3"), "unit_price": D("1000000"), "discount_percent": D("10")},
                                 {"product": self.product2, "qty": D("20"), "unit_price": D("12500"), "discount_percent": D("0")}])
        self.assertEqual(sale.total, D("2950000"))                         # 3×1jt−10% + 20×12.500
        ss.confirm_sale(sale.pk, self.users["sales"])
        d = self.ship(sale, [(self.product, "3"), (self.product2, "20")])
        p = ss.add_payment(sale.pk, self.users["sales"], timezone.localdate(), D("1000000"), "transfer")
        with self.assertRaises(BusinessError):                             # masih ada SJ aktif → tidak bisa batal
            ss.cancel_sale(sale.pk, self.users["admin"], "pelanggan batal")
        void_delivery(d.pk, self.users["admin"], "pelanggan batal")
        payment = p[0] if isinstance(p, tuple) else p
        ss.void_payment(payment.pk, self.users["admin"], "uang dikembalikan")
        ss.cancel_sale(sale.pk, self.users["admin"], "pelanggan batal")
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.CANCELLED)
        self.assertEqual((level(self.product, self.gsby), level(self.product2, self.gsby)), start)
        self.assert_ledger()
        self.pages_ok("admin", reverse("sale_detail", args=[sale.pk]), reverse("audit_list"))


class FinanceCashTests(E2EMixin, TestCase):
    """Tagihan supplier → bayar sebagian → kas keluar otomatis → batal bayar mengembalikan saldo."""

    def test_bill_payment_moves_cash(self):
        from finance import services as fs
        today = timezone.localdate()
        fs.add_cash(self.fin, {"branch": self.sby, "book": "besar", "date": today, "description": "Modal",
                               "category": "lain", "amount_in": D("10000000"), "amount_out": D("0")})
        start = fs.balance(self.sby, "besar")
        bill = fs.create_bill(self.fin, {"kind": "supplier", "branch": self.sby, "vendor": "PT Siemens",
                                         "date": today, "due_date": today + dt.timedelta(days=30), "amount": D("4000000")})
        pay = fs.pay_bill(self.fin, bill.pk, today, D("2500000"), "besar")
        bill.refresh_from_db()
        self.assertEqual((bill.amount_paid, bill.balance), (D("2500000"), D("1500000")))
        self.assertEqual(fs.balance(self.sby, "besar"), start - D("2500000"))
        with self.assertRaises(BusinessError):                             # melebihi sisa
            fs.pay_bill(self.fin, bill.pk, today, D("2000000"), "besar")
        fs.void_payment(self.fin, pay.pk, "salah nominal")
        bill.refresh_from_db()
        self.assertEqual(bill.amount_paid, D("0"))
        self.assertEqual(fs.balance(self.sby, "besar"), start)
        self.pages_ok("fin", reverse("cash_book", args=["besar"]), reverse("bill_list"), reverse("receivable_list"))
