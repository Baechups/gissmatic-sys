"""Data penjualan per cabang: Sales JKT tidak bisa melihat SBY dan sebaliknya; Owner/Admin melihat semua."""
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import Branch
from core.tests_base import PASSWORD, Fixtures

from .models import Payment, Sale


class SalesBranchTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.sales_jkt = User.objects.create_user(username="salesjkt", password=PASSWORD, branch=cls.jkt)
        cls.sales_jkt.groups.add(Group.objects.get(name="sales"))
        cls.nobranch = User.objects.create_user(username="salesx", password=PASSWORD)
        cls.nobranch.groups.add(Group.objects.get(name="sales"))

        day = timezone.localdate().replace(day=1)    # laporan default = bulan berjalan; tanggal tetap bikin tes gagal di bulan lain

        def sale(no, branch, total):
            s = Sale.objects.create(number=no, date=day, customer=cls.customer, warehouse=cls.gsby,
                                    branch=branch, status=Sale.CONFIRMED, customer_name=cls.customer.name,
                                    total=Decimal(total), amount_paid=Decimal("100"))
            Payment.objects.create(sale=s, date=day, amount=Decimal("100"), created_by=cls.users["admin"])
            return s
        cls.s_sby = sale("SBY-1", cls.sby, "1000")
        cls.s_jkt = sale("JKT-1", cls.jkt, "7000")

    def get(self, user, name, args=None, **params):
        self.client.force_login(user)
        return self.client.get(reverse(name, args=args), params)

    def test_lists_locked_to_own_branch(self):
        for user, mine, other in [(self.users["sales"], "SBY-1", "JKT-1"), (self.sales_jkt, "JKT-1", "SBY-1")]:
            r = self.get(user, "sale_list", branch=self.s_sby.branch_id if mine == "JKT-1" else self.jkt.pk)
            self.assertEqual([s.number for s in r.context["page"]], [mine])   # ?branch= cabang lain diabaikan
            r = self.get(user, "payment_list")
            self.assertEqual([p.sale.number for p in r.context["page"]], [mine])
            self.assertNotContains(r, other)

    def test_report_locked(self):
        r = self.get(self.sales_jkt, "sales_report", preset="year", branch=self.sby.pk)
        self.assertEqual(r.context["r"]["branch"], self.jkt)
        self.assertEqual(r.context["r"]["total_sales"], Decimal("7000"))
        self.assertEqual(r.context["r"]["receivable_all"], Decimal("6900"))
        self.assertEqual(list(r.context["branches"]), [self.jkt])
        self.assertEqual(self.get(self.nobranch, "sales_report").status_code, 403)

    def test_manager_sees_all_and_can_filter(self):
        for role in ("owner", "admin"):
            r = self.get(self.users[role], "sale_list")
            self.assertEqual({s.number for s in r.context["page"]}, {"SBY-1", "JKT-1"})
            r = self.get(self.users[role], "sales_report", preset="year", branch=self.jkt.pk)
            self.assertEqual(r.context["r"]["total_sales"], Decimal("7000"))
            r = self.get(self.users[role], "sales_report", preset="year")
            self.assertEqual(r.context["r"]["total_sales"], Decimal("8000"))

    def test_other_branch_detail_and_actions_forbidden(self):
        self.assertEqual(self.get(self.sales_jkt, "sale_detail", [self.s_sby.pk]).status_code, 403)
        self.assertEqual(self.get(self.sales_jkt, "sale_detail", [self.s_jkt.pk]).status_code, 200)
        self.assertEqual(self.get(self.sales_jkt, "payment_add", [self.s_sby.pk]).status_code, 403)
        self.client.force_login(self.sales_jkt)
        for name in ("sale_confirm", "sale_copy", "sale_delete"):
            self.assertEqual(self.client.post(reverse(name, args=[self.s_sby.pk])).status_code, 403, name)
        self.assertEqual(Sale.objects.count(), 2)   # tidak ada salinan/hapus
        self.assertEqual(self.get(self.users["owner"], "sale_detail", [self.s_jkt.pk]).status_code, 200)

    def test_dashboard_scoped(self):
        r = self.get(self.sales_jkt, "dashboard")
        self.assertEqual([s.number for s in r.context["recent_sales"]], ["JKT-1"])
        self.assertEqual(r.context["receivable"], Decimal("6900"))
        r = self.get(self.users["owner"], "dashboard")
        self.assertEqual(r.context["receivable"], Decimal("7800"))

    def test_invoice_and_delivery_locked(self):

        from delivery.models import Delivery
        from invoicing import services as inv_services
        inv = {s.pk: inv_services.create_invoice(s.pk, self.users["admin"], timezone.localdate())[0]
               for s in (self.s_sby, self.s_jkt)}
        sj = {s.pk: Delivery.objects.create(number=f"SJ-{s.number}", date=timezone.localdate(), sale=s, warehouse=self.gsby,
                                            ship_to_name=s.customer_name) for s in (self.s_sby, self.s_jkt)}
        r = self.get(self.sales_jkt, "invoice_list", branch=self.sby.pk)
        self.assertEqual([i.sale.number for i in r.context["page"]], ["JKT-1"])
        r = self.get(self.sales_jkt, "delivery_list", tab="done")
        self.assertEqual([d.number for d in r.context["page"]], ["SJ-JKT-1"])
        for name, pk in [("invoice_detail", inv[self.s_sby.pk].pk), ("invoice_xlsx", inv[self.s_sby.pk].pk),
                         ("invoice_create", self.s_sby.pk), ("delivery_detail", sj[self.s_sby.pk].pk),
                         ("delivery_xlsx", sj[self.s_sby.pk].pk), ("delivery_edit", sj[self.s_sby.pk].pk),
                         ("delivery_create", self.s_sby.pk)]:
            self.assertEqual(self.get(self.sales_jkt, name, [pk]).status_code, 403, name)
        self.assertEqual(self.get(self.sales_jkt, "invoice_detail", [inv[self.s_jkt.pk].pk]).status_code, 200)
        self.client.force_login(self.sales_jkt)
        self.assertEqual(self.client.post(reverse("delivery_void", args=[sj[self.s_sby.pk].pk])).status_code, 403)
        self.assertFalse(Delivery.objects.get(pk=sj[self.s_sby.pk].pk).is_void)
        # Owner melihat semua
        r = self.get(self.users["owner"], "delivery_list", tab="done")
        self.assertEqual({d.number for d in r.context["page"]}, {"SJ-SBY-1", "SJ-JKT-1"})
        self.assertEqual(self.get(self.users["owner"], "invoice_list").context["page"].paginator.count, 2)
