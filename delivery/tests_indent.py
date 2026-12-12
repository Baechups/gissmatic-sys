"""v1.10.34: PO Indent & pengiriman parsial — kirim parsial, tunggu lengkap, kedatangan sebagian, cegah kirim ganda."""
import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD
from inventory.models import Product
from inventory.services import ensure_levels, record_opening
from purchasing.services import create_po, create_receipt
from sales import services as sales_services
from sales.models import Sale, SaleLine
from sales.tests import SaleMixin

from . import indent, services

D = Decimal


class POIndentTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def setUp(self):
        self.today = timezone.localdate()
        self.a = Product.objects.create(sku="BRG-A", name="Barang A", unit="unit")      # ready stock 25
        self.b = Product.objects.create(sku="BRG-B", name="Barang B", unit="unit")      # indent (stok 0)
        for p in (self.a, self.b):
            ensure_levels(p)
        record_opening(self.a, self.gsby, D("25"), self.users["gudang"])

    def order(self, method, lines, supply=None, deadline=None):
        h = {"date": self.today, "customer": self.customer, "warehouse": self.gsby, "customer_po": "PO-777",
             "customer_po_date": self.today, "notes": "", "delivery_method": method, "indent_deadline": deadline}
        rows = [{"product": p, "qty": D(q), "unit_price": D("1000"), "discount_percent": D("0"),
                 **({"supply": supply[i]} if supply else {})} for i, (p, q) in enumerate(lines)]
        s, _ = sales_services.save_draft(self.users["sales"], h, rows)
        sales_services.confirm_sale(s.pk, self.users["sales"])
        s.refresh_from_db()
        return s

    def ship(self, s, qtys):
        lines = [{"sale_line": s.lines.get(product=p), "qty": D(q), "serial_numbers": ""} for p, q in qtys]
        return services.create_delivery(self.users["gudang"], s.pk, {"date": self.today}, lines)[0]

    def receive(self, p, qty):
        create_receipt(self.users["gudang"], {"date": self.today, "supplier": "Principal"},
                       [{"type_code": p.sku, "qty": D(qty), "warehouse": self.gsby}])

    def group(self, s):
        return next((g for g in indent.board() if g.sale.pk == s.pk), None)

    def row(self, s, p):
        g = self.group(s)
        return next((l for l in g.lines if l.product_id == p.pk), None) if g else None

    # ------------------------------------------------------------------ input pesanan
    def test_supply_auto_from_stock_and_saved_from_form(self):
        s = self.order(Sale.PARTIAL_SHIP, [(self.a, "10"), (self.b, "5")], deadline=self.today + dt.timedelta(days=10))
        sup = {l.product_sku: (l.supply, l.deadline) for l in s.lines.all()}
        self.assertEqual(sup["BRG-A"][0], SaleLine.READY)
        self.assertEqual(sup["BRG-B"], (SaleLine.INDENT, self.today + dt.timedelta(days=10)))
        # dipilih manual oleh marketing → dipakai apa adanya
        s2 = self.order(Sale.COMPLETE_SHIP, [(self.a, "1")], supply=["indent"])
        self.assertEqual((s2.delivery_method, s2.lines.get().supply), (Sale.COMPLETE_SHIP, SaleLine.INDENT))
        # lewat form web
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"))
        self.assertContains(r, "js-stock")                     # kolom Delivery: Ex-stock / Indent dari stok gudang

    # ------------------------------------------------------------------ v1.10.40: indent tidak mengurangi stok
    def test_indent_does_not_reduce_stock_and_arrivals_go_to_old_indent_first(self):
        level = lambda p: p.levels.get(warehouse=self.gsby).qty                       # noqa: E731
        s = self.order(Sale.PARTIAL_SHIP, [(self.a, "10"), (self.b, "5")])
        self.assertEqual((level(self.a), level(self.b)), (D("15"), D("0")))         # ready dipotong, indent tidak
        self.receive(self.b, "3")                                                     # barang indent datang 3
        self.assertEqual(level(self.b), D("3"))
        # pesanan baru: 3 unit yang datang = jatah pesanan indent lama → otomatis indent, stok tidak diambil
        s2 = self.order(Sale.PARTIAL_SHIP, [(self.b, "2")])
        self.assertEqual((s2.lines.get().supply, level(self.b)), (SaleLine.INDENT, D("3")))
        s3 = self.order(Sale.PARTIAL_SHIP, [(self.b, "2")], supply=["ready"])        # dipilih ready → tetap jadi indent
        self.assertEqual((s3.lines.get().supply, level(self.b)), (SaleLine.INDENT, D("3")))
        self.assertEqual(self.row(s, self.b).avail, D("3"))
        self.assertEqual((self.row(s2, self.b).avail, self.row(s3, self.b).avail), (D("0"), D("0")))
        with self.assertRaises(BusinessError):
            self.ship(s2, [(self.b, "2")])
        self.ship(s, [(self.b, "3")])                                                 # SJ memotong stok → 0
        self.assertEqual(level(self.b), D("0"))
        self.receive(self.b, "10")                                                    # stok bebas 10 − 2 − 2 − 2 = 4
        s4 = self.order(Sale.PARTIAL_SHIP, [(self.b, "4")])
        self.assertEqual((s4.lines.get().supply, level(self.b)), (SaleLine.READY, D("6")))
        self.assertFalse(self.b.levels.filter(qty__lt=0).exists())

    def test_priority_set_by_marketing_overrides_date(self):
        old = self.order(Sale.PARTIAL_SHIP, [(self.b, "3")])                         # pesanan lama
        new = self.order(Sale.PARTIAL_SHIP, [(self.b, "2")])
        self.receive(self.b, "2")
        self.assertEqual((self.row(old, self.b).avail, self.row(new, self.b).avail), (D("2"), D("0")))  # urut tanggal
        ln = new.lines.get()
        self.client.login(username="sales", password=PASSWORD)                         # marketing mana pun
        r = self.client.get(reverse("indent_line_edit", args=[ln.pk]))
        self.assertContains(r, "Prioritas jatah barang datang")
        self.assertContains(r, "Antrean barang")
        r = self.client.post(reverse("indent_line_edit", args=[ln.pk]),
                             {"deadline": "", "supply": "indent", "indent_po_line": "", "indent_priority": "1"})
        self.assertEqual(r.status_code, 302)
        ln.refresh_from_db()
        self.assertEqual(ln.indent_priority, 1)
        self.assertEqual((self.row(old, self.b).avail, self.row(new, self.b).avail), (D("0"), D("2")))  # disalip
        from core.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(action="penjualan.po_indent_ubah", data__sesudah__prioritas=1).exists())
        with self.assertRaises(BusinessError):                                          # jatahnya sudah pindah
            self.ship(old, [(self.b, "2")])
        self.ship(new, [(self.b, "2")])
        board = self.client.get(reverse("delivery_list"), {"tab": "indent"})
        self.assertContains(board, "Urutan jatah barang datang")
        self.assertContains(board, "urut tgl")
        self.assertContains(self.client.get(reverse("indent_line_edit", args=[self.order(
            Sale.PARTIAL_SHIP, [(self.a, "1")]).lines.get().pk])), "sudah <b>dicadangkan</b>")   # baris ready
        # kosongkan lagi → kembali urut tanggal; angka 0 ditolak
        r = self.client.post(reverse("indent_line_edit", args=[old.lines.get().pk]),
                             {"deadline": "", "supply": "indent", "indent_po_line": "", "indent_priority": "0"})
        self.assertEqual(r.status_code, 200)

    def test_confirm_message_mentions_indent(self):
        s = self.order(Sale.PARTIAL_SHIP, [(self.a, "1"), (self.b, "1")])
        self.assertIn("barang indent tidak mengurangi stok", sales_services.confirm_note(s))
        s.auto_indent = ["BRG-B"]
        self.assertIn("dijadikan indent: BRG-B", sales_services.confirm_note(s))
        self.assertEqual(sales_services.confirm_note(self.order(Sale.PARTIAL_SHIP, [(self.a, "1")])),
                         f"Stok {self.gsby.name} sudah dikurangi.")

    # ------------------------------------------------------------------ 1. kirim parsial
    def test_partial_ready_first_then_indent_after_arrival(self):
        s = self.order(Sale.PARTIAL_SHIP, [(self.a, "10"), (self.b, "5")])
        g = self.group(s)
        self.assertTrue(g.can_ship and not g.ready_all)
        self.assertEqual(self.row(s, self.a).arrival, indent.ARR_READY)
        self.assertEqual(self.row(s, self.b).arrival, indent.ARR_NONE)
        with self.assertRaises(BusinessError):                       # B belum datang
            self.ship(s, [(self.a, "10"), (self.b, "1")])
        self.ship(s, [(self.a, "10")])                                # barang ready dikirim dulu
        self.assertIsNone(self.row(s, self.a))                       # A keluar dari daftar aktif
        rb = self.row(s, self.b)
        self.assertEqual((rb.shipping, rb.rem, rb.sent), (indent.SHIP_NONE, D("5"), D("0")))
        self.assertEqual(Sale.objects.filter(customer_po="PO-777").count(), 1)   # tidak ada PO penjualan baru
        self.receive(self.b, "5")
        rb = self.row(s, self.b)
        self.assertEqual((rb.arrival, rb.arrived, rb.avail), (indent.ARR_FULL, D("5"), D("5")))
        self.ship(s, [(self.b, "5")])
        self.assertIsNone(self.group(s))
        self.assertIn(s.lines.get(product=self.b).pk, [l.pk for l in indent.history()])
        self.assertEqual(services.delivery_status(s), "done")
        self.assertEqual(s.deliveries.count(), 2)

    # ------------------------------------------------------------------ 2. tunggu lengkap
    def test_complete_waits_for_all_then_one_sj(self):
        s = self.order(Sale.COMPLETE_SHIP, [(self.a, "10"), (self.b, "5")])
        g = self.group(s)
        labels = {l.product_sku: l.arrival_label for l in g.lines}
        self.assertEqual(labels, {"BRG-A": "Ready — menunggu pesanan lengkap", "BRG-B": "Indent — belum datang"})
        self.assertFalse(g.can_ship)
        with self.assertRaises(BusinessError):                       # barang ready ditahan
            self.ship(s, [(self.a, "10")])
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertContains(r, "tunggu lengkap")
        self.assertFalse(r.context["complete_ready"])
        self.receive(self.b, "5")
        g = self.group(s)
        self.assertTrue(g.ready_all and g.can_ship)
        self.assertEqual({l.arrival for l in g.lines}, {indent.ARR_READY, indent.ARR_FULL})
        with self.assertRaises(BusinessError):                       # harus memuat seluruh sisa
            self.ship(s, [(self.a, "10")])
        self.ship(s, [(self.a, "10"), (self.b, "5")])
        self.assertIsNone(self.group(s))
        self.assertEqual({l.product_sku for l in indent.history()} >= {"BRG-A", "BRG-B"}, True)

    # ------------------------------------------------------------------ 3. kedatangan sebagian
    def test_partial_arrival(self):
        s = self.order(Sale.PARTIAL_SHIP, [(self.b, "4")])
        self.receive(self.b, "2")
        rb = self.row(s, self.b)
        self.assertEqual((rb.arrival, rb.arrived, rb.avail), (indent.ARR_PART, D("2"), D("2")))
        with self.assertRaises(BusinessError):                       # hanya 2 yang tersedia
            self.ship(s, [(self.b, "3")])
        self.ship(s, [(self.b, "2")])
        rb = self.row(s, self.b)
        self.assertEqual((rb.arrival, rb.shipping, rb.sent, rb.rem, rb.arrived),
                         (indent.ARR_PART, indent.SHIP_PART, D("2"), D("2"), D("2")))
        self.receive(self.b, "2")
        self.assertEqual(self.row(s, self.b).arrival, indent.ARR_FULL)
        self.ship(s, [(self.b, "2")])
        self.assertIsNone(self.group(s))
        # tunggu lengkap + datang sebagian → belum bisa SJ
        s2 = self.order(Sale.COMPLETE_SHIP, [(self.a, "1"), (self.b, "3")])
        self.receive(self.b, "1")
        g = self.group(s2)
        self.assertEqual(self.row(s2, self.b).arrival, indent.ARR_PART)
        self.assertFalse(g.can_ship)

    # ------------------------------------------------------------------ 4. cegah kirim ganda
    def test_no_double_shipping(self):
        s = self.order(Sale.PARTIAL_SHIP, [(self.a, "10"), (self.b, "5")])
        d = self.ship(s, [(self.a, "6")])
        with self.assertRaises(BusinessError):                       # sisa A tinggal 4
            self.ship(s, [(self.a, "5")])
        self.ship(s, [(self.a, "4")])
        with self.assertRaises(BusinessError):                       # A sudah terkirim semua
            self.ship(s, [(self.a, "1")])
        # ubah SJ: menambah qty melebihi sisa/stok ditolak
        with self.assertRaises(BusinessError):
            services.update_delivery(self.users["gudang"], d.pk, {"date": self.today},
                                     [{"sale_line": s.lines.get(product=self.a), "qty": D("7"), "serial_numbers": ""}])
        # batal SJ → qty kembali jadi sisa yang bisa dikirim lagi
        services.void_delivery(d.pk, self.users["admin"], "salah kirim")
        self.assertEqual(services.delivered_map(s).get(s.lines.get(product=self.a).pk), D("4"))
        self.ship(s, [(self.a, "6")])
        # FIFO: pesanan lama mendapat barang indent duluan
        s_new = self.order(Sale.PARTIAL_SHIP, [(self.b, "5")])
        self.receive(self.b, "5")
        self.assertEqual(self.row(s, self.b).avail, D("5"))
        self.assertEqual(self.row(s_new, self.b).avail, D("0"))
        with self.assertRaises(BusinessError):
            self.ship(s_new, [(self.b, "1")])

    # ------------------------------------------------------------------ tab PO Indent
    def test_board_page_filters_edit_and_excel(self):
        s = self.order(Sale.COMPLETE_SHIP, [(self.a, "10"), (self.b, "5")], deadline=self.today - dt.timedelta(days=1))
        po = create_po(self.users["admin"], {"supplier": "GISS", "reference": "SSS30OKT26-FA", "title": "DRAFT INDENT FA",
                                             "order_date": self.today - dt.timedelta(days=2)},
                       [{"type_code": "BRG-B", "qty": D("5")}])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("delivery_list"), {"tab": "indent"})
        self.assertEqual(r.context["indent_count"], 2)
        self.assertContains(r, "PO-777")
        self.assertContains(r, "Tunggu lengkap")
        self.assertContains(r, "Indent — belum datang")
        self.assertEqual(r.context["late_count"], 1)
        # filter & pencarian
        g = lambda **p: self.client.get(reverse("delivery_list"), {"tab": "indent", **p}).context["groups"]  # noqa: E731
        self.assertEqual(len(g(q="PO-777")), 1)
        self.assertEqual(len(g(q="tidak-ada")), 0)
        self.assertEqual([l.product_sku for l in g(kedatangan=indent.ARR_NONE)[0].lines], ["BRG-B"])
        self.assertEqual(len(g(siap="1")), 0)
        self.assertEqual(len(g(metode=Sale.PARTIAL_SHIP)), 0)
        self.assertEqual(len(g(deadline="lewat")), 1)
        # ubah: deadline + hubungkan ke Order List → draft indent & No. PO KJ
        lb = s.lines.get(product=self.b)
        r = self.client.get(reverse("indent_line_edit", args=[lb.pk]))
        self.assertContains(r, "SSS30OKT26-FA")
        pl = po.lines.get()
        self.client.post(reverse("indent_line_edit", args=[lb.pk]), {"deadline": self.today + dt.timedelta(days=5),
                                                                       "supply": "indent", "indent_po_line": pl.pk})
        row = self.row(s, self.b)
        self.assertEqual((row.kj_number, row.draft_date, row.deadline),
                         ("SSS30OKT26-FA", self.today - dt.timedelta(days=2), self.today + dt.timedelta(days=5)))
        # Excel satu baris per barang
        r = self.client.get(reverse("delivery_list"), {"tab": "indent", "export": "xlsx"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("spreadsheet", r["Content-Type"])
        # barang datang lengkap → penanda siap SJ + tombol Buat SJ
        self.receive(self.b, "5")
        r = self.client.get(reverse("delivery_list"), {"tab": "indent"})
        self.assertContains(r, "Lengkap — siap SJ")
        self.assertContains(r, reverse("delivery_create", args=[s.pk]))
        # cabang lain tidak melihat
        from django.contrib.auth.models import Group

        from accounts.models import User
        from core.models import Branch
        u = User.objects.create_user(username="sjkt", password=PASSWORD, branch=Branch.objects.get(code="JKT"))
        u.groups.add(Group.objects.get(name="sales"))
        self.client.login(username="sjkt", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("delivery_list"), {"tab": "indent"}).context["groups"], [])
        self.assertEqual(self.client.get(reverse("indent_line_edit", args=[lb.pk])).status_code, 403)
        # riwayat
        self.client.login(username="gudang", password=PASSWORD)
        self.ship(s, [(self.a, "10"), (self.b, "5")])
        r = self.client.get(reverse("delivery_list"), {"tab": "indent", "riwayat": "1"})
        self.assertContains(r, "BRG-B")
        self.assertContains(r, "Terkirim")
