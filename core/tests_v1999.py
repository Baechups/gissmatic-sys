"""v1.9.99: dashboard gaya Matrix, menu samping lipat + Favorit + Cari menu, bar atas bertab, mode terang/gelap."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import Branch
from finance.models import CashEntry
from sales.models import Payment, Sale

from .dashboard import short
from .tests_base import PASSWORD, Fixtures


class DashboardMatrixTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.today = timezone.localdate()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.finance = User.objects.create_user(username="fin", password=PASSWORD, branch=cls.sby)
        cls.finance.groups.add(Group.objects.get(name="finance"))
        prev = (cls.today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)

        def sale(no, branch, total, date, paid="0", retur="0"):
            s = Sale.objects.create(number=no, date=date, customer=cls.customer, warehouse=cls.gsby, branch=branch,
                                    status=Sale.CONFIRMED, customer_name=cls.customer.name, total=Decimal(total),
                                    amount_paid=Decimal(paid) + Decimal(retur))
            if Decimal(paid):
                Payment.objects.create(sale=s, date=cls.today, amount=Decimal(paid), method="transfer",
                                       created_by=cls.users["admin"])
            if Decimal(retur):
                Payment.objects.create(sale=s, date=cls.today, amount=Decimal(retur), method=Payment.RETUR,
                                       created_by=cls.users["admin"])
            return s
        sale("SBY-1", cls.sby, "3000000", cls.today, paid="1000000", retur="500000")
        sale("SBY-0", cls.sby, "2000000", prev)
        sale("JKT-1", cls.jkt, "9000000", cls.today)
        for cat, amt in (("gaji", "400000"), ("transfer", "999999"), ("operasional", "100000")):
            CashEntry.objects.create(branch=cls.sby, book="besar", date=cls.today, description=cat, category=cat,
                                     amount_out=Decimal(amt))
        CashEntry.objects.create(branch=cls.sby, book="besar", date=cls.today, description="batal", category="pajak",
                                 amount_out=Decimal("777"), is_void=True)

    def dash(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("dashboard"))

    def test_short_number(self):
        self.assertEqual(short(Decimal("1250000000")), ("1,25", "M"))
        self.assertEqual(short(430_000_000), ("430", "jt"))
        self.assertEqual(short(2_460_000), ("2,46", "jt"))
        self.assertEqual(short(0), ("0", ""))

    def test_daily_sales_widget(self):
        """v1.10.80: widget Penjualan harian — hari ini + 14 hari, dinyalakan sendiri."""
        owner = self.users["owner"]
        r = self.dash(owner)
        d = r.context["mx_daily"]
        self.assertEqual((d["num"], d["count"]), (("12", "jt"), 2))            # SBY 3 jt + JKT 9 jt
        self.assertEqual(len(d["days"]), 14)
        self.assertTrue(d["days"][-1]["now"])
        self.assertEqual((d["days"][-1]["h"], d["days"][-1]["mil"]), (100, "12"))
        self.assertNotIn("harian", [w["key"] for w in r.context["dash_cards"]])   # bukan bawaan
        self.assertIn("harian", [w["key"] for w in r.context["dash_choices"]])
        owner.dashboard_layout = {"v": 2, "show": ["harian"], "size": {}}
        owner.save(update_fields=["dashboard_layout"])
        r = self.dash(owner)
        self.assertEqual([(w["key"], w["size"]) for w in r.context["dash_cards"]], [("harian", 2)])
        self.assertContains(r, "Penjualan harian")
        self.assertContains(r, f"date_from={self.today.isoformat()}")

    def test_owner_kpis_series_and_cards(self):
        r = self.dash(self.users["owner"])
        k = {x["label"]: x for x in r.context["mx_kpis"]}                    # widget "Angka lain" (v1.10.65)
        self.assertEqual(list(k), ["Lewat jatuh tempo", "Jatuh tempo 7 hari", "Margin laba kotor"])
        c = r.context["mx_cards"]                                              # 3 kartu bawaan dashboard ringkas
        self.assertEqual(c["sales"]["num"], ("12", "jt"))
        self.assertEqual((c["sales"]["delta"], c["sales"]["count"]), (500.0, 2))  # 12 jt vs 2 jt bulan lalu
        self.assertEqual(c["paid"]["num"], ("1", "jt"))                        # retur (nota kredit) bukan uang masuk
        self.assertEqual(c["paid"]["count"], 1)
        self.assertEqual(c["recv"]["num"], ("12,5", "jt"))
        self.assertEqual(len(c["sales"]["spark"]), 12)
        self.assertContains(r, "+500%")
        ser = r.context["mx_series"]
        self.assertEqual(len(ser), 24)
        self.assertEqual((ser[-1]["sales"], ser[-1]["paid"], ser[-1]["count"]), (12_000_000.0, 1_000_000.0, 2))
        # piutang akhir bulan = semua penjualan − semua pembayaran (termasuk retur) = sisa tagihan sekarang
        self.assertEqual(ser[-1]["receivable"], 14_000_000 - 1_500_000.0)
        self.assertEqual(ser[-2]["receivable"], 2_000_000.0)
        self.assertEqual(r.context["mx_aging"]["total"], Decimal("12500000"))
        self.assertEqual(r.context["mx_cash"]["total"], Decimal("500000"))     # tanpa transfer & entri batal
        self.assertEqual([x["name"] for x in r.context["mx_cash"]["rows"]], ["Gaji & tunjangan", "Operasional"])
        self.assertNotContains(r, 'id="mx-chart"')                            # Arus Penjualan bukan bawaan lagi
        self.client.post(reverse("dashboard_layout"), '{"show": ["arus"]}', content_type="application/json")
        r = self.client.get(reverse("dashboard"))
        self.assertContains(r, 'id="mx-chart"')
        self.assertRegex(r.content.decode(), r"js/dashboard(\.[0-9a-f]+)?\.js")

    def test_sales_branch_scope_and_no_owner_cards(self):
        r = self.dash(self.users["sales"])                                       # Sales SBY
        k = {x["label"]: x for x in r.context["mx_kpis"]}
        self.assertNotIn("Margin laba kotor", k)
        self.assertIn("Stok rendah", k)
        self.assertEqual(r.context["mx_series"][-1]["sales"], 3_000_000.0)    # JKT tidak ikut
        self.assertNotIn("mx_cash", r.context)
        self.assertNotContains(r, "JKT-1")

    def test_finance_sees_cash_card_others_plain(self):
        r = self.dash(self.finance)
        self.assertIn("mx_cash", r.context)
        for role in ("gudang", "karyawan"):
            r = self.dash(self.users[role])
            self.assertEqual(r.status_code, 200)
            self.assertNotContains(r, 'class="mx-kpis')
            self.assertNotContains(r, 'class="kc"')

    def test_navigation_shell(self):
        r = self.dash(self.users["owner"])
        for part in ('data-g="penjualan"', 'data-g="finance"', 'data-g="favorit"', 'id="palette"',
                     'data-theme-set="dark"', 'data-theme-set="light"', 'class="user-menu"',
                     'localStorage.getItem("erp.theme")'):
            self.assertContains(r, part)
        self.assertRegex(r.content.decode(), r"js/nav(\.[0-9a-f]+)?\.js")       # produksi: nama file berversi (hash)
        r = self.dash(self.users["karyawan"])
        self.assertNotContains(r, 'data-g="finance"')
        self.assertNotContains(r, 'data-g="penjualan"')
        self.assertContains(r, 'data-theme-set="dark"')
