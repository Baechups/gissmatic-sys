"""v1.10.108: angka & widget dashboard mengikuti cabang user — Sales/Gudang hanya cabangnya, Owner/Admin semua cabang."""
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import Branch
from inventory.models import Product
from inventory.services import ensure_levels, record_opening
from sales import services

from .tests_base import PASSWORD, Fixtures


class DashboardBranchTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, full_name="Sales Jkt",
                                                 branch=cls.jkt)
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))
        record_opening(cls.product, cls.gjkt, Decimal("10"), cls.users["gudang"])
        cls.low = Product.objects.create(sku="LOW-1", name="Barang Menipis", unit="unit", min_stock=Decimal("5"))
        ensure_levels(cls.low)                                   # stok 0 di GSBY & GJKT → rendah di dua cabang
        cls.sale_sby = cls.sell(cls.users["sales"], cls.gsby, "1")       # Rp 1.000.000
        cls.sale_jkt = cls.sell(cls.sales_jkt, cls.gjkt, "3")            # Rp 3.000.000

    @classmethod
    def sell(cls, user, wh, qty):
        header = {"date": timezone.localdate(), "customer": cls.customer, "warehouse": wh, "tax_enabled": False,
                  "customer_po": "", "notes": ""}
        lines = [{"product": cls.product, "qty": Decimal(qty), "unit_price": cls.product.sell_price,
                  "discount_percent": Decimal("0")}]
        sale, _ = services.save_draft(user, header, lines)
        services.confirm_sale(sale.pk, user)
        return sale

    def ctx(self, username):
        self.client.logout()
        self.client.login(username=username, password=PASSWORD)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        return r.context

    def test_sales_numbers_follow_branch(self):
        for username, count, total, branches in (("sales", 1, 1e6, {self.sby.pk}), ("salesjkt", 1, 3e6, {self.jkt.pk}),
                                                 ("owner", 2, 4e6, {self.sby.pk, self.jkt.pk}),
                                                 ("admin", 2, 4e6, {self.sby.pk, self.jkt.pk})):
            with self.subTest(user=username):
                c = self.ctx(username)
                self.assertEqual(c["mx_cards"]["sales"]["count"], count)              # kartu Penjualan bulan ini
                self.assertEqual(c["mx_series"][-1]["sales"], total)                  # Arus Penjualan
                self.assertEqual(c["mx_series"][-1]["receivable"], total)
                self.assertEqual(c["mx_cards"]["recv"]["count"], count)               # kartu Piutang
                self.assertEqual(c["mx_daily"]["count"], count)                       # Penjualan harian
                self.assertEqual(float(c["mx_cust"]["total"]), total)                 # Pelanggan Teratas
                self.assertEqual(float(c["mx_cat"]["total"]), total)                  # Penjualan per Kategori
                self.assertEqual(float(c["mx_aging"]["total"]), total)                # Umur Piutang
                self.assertEqual({s.branch_id for s in c["recent_sales"]}, branches)  # Transaksi Terbaru

    def test_owner_sees_branch_breakdown(self):
        """v1.10.111: kartu Penjualan bulan ini & Penjualan harian memecah total per cabang — hanya Owner."""
        c = self.ctx("owner")
        for rows in (c["mx_cards"]["sales"]["branches"], c["mx_daily"]["branches"]):
            got = {r["id"]: (r["count"], r["num"], r["pct"]) for r in rows}
            self.assertEqual(got[self.sby.pk], (1, ("1", "jt"), 25.0))
            self.assertEqual(got[self.jkt.pk], (1, ("3", "jt"), 75.0))
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, "kc-br")
        for username in ("admin", "sales", "salesjkt"):
            with self.subTest(user=username):
                c = self.ctx(username)
                self.assertNotIn("branches", c["mx_cards"]["sales"])
                self.assertNotIn("branches", c["mx_daily"])
                self.assertNotContains(self.client.get(reverse("dashboard")), "kc-br")

    def test_low_stock_follows_branch(self):
        for username, whs in (("sales", {"GSBY"}), ("salesjkt", {"GJKT"}), ("gudang", {"GSBY"}),
                              ("owner", {"GSBY", "GJKT"})):
            with self.subTest(user=username):
                c = self.ctx(username)
                self.assertEqual({lv.warehouse.code for lv in c["low_stock"] if lv.product_id == self.low.pk}, whs)
                self.assertEqual({lv.warehouse.code for lv in c["low_stock"]} - {"GSBY", "GJKT"}, set())
                self.assertEqual(c["low_stock_n"], len(c["low_stock"]))

    def test_user_without_branch_sees_nothing(self):
        u = User.objects.create_user(username="tanpacabang", password=PASSWORD, full_name="Tanpa Cabang")
        u.groups.add(Group.objects.get(name="sales"))
        c = self.ctx("tanpacabang")
        self.assertEqual(c["mx_cards"]["sales"]["count"], 0)
        self.assertEqual(c["low_stock_n"], 0)
