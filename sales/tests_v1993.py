"""v1.9.93: piutang — umur piutang, kartu piutang (statement), pengingat jatuh tempo di lonceng."""
import datetime as dt
import io
from decimal import Decimal

from django.contrib.auth.models import Group
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import User
from core.models import Branch
from core.tests_base import PASSWORD
from invoicing.services import create_invoice

from . import receivables as ar
from . import services
from .tests import SaleMixin


class ReceivableTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def invoiced(self, days_ago, qty="1", user=None):
        """Penjualan terkonfirmasi + invoice yang jatuh tempo `days_ago` hari lalu (negatif = belum)."""
        today = timezone.localdate()
        due = today - dt.timedelta(days=days_ago)
        s = self.make_sale(qty=qty, user=user, date=min(today, due))
        services.confirm_sale(s.pk, self.users["sales"])
        create_invoice(s.pk, self.users["admin"], min(today, due), due_date=due, number=f"INV-{s.pk}")
        s.refresh_from_db()
        return s

    def test_aging_buckets(self):
        self.invoiced(-10)                  # belum jatuh tempo
        self.invoiced(5)                    # telat 1–30
        self.invoiced(45)                   # telat 31–60
        self.invoiced(75)                   # > 60
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])    # belum invoice
        tot = ar.summarize(ar.items())
        m = Decimal("1000000")
        self.assertEqual([tot[k] for k, _ in ar.BUCKETS], [m, m, m, m, m])
        self.assertEqual(tot["total"], 5 * m)
        cust = ar.by_customer(ar.items())
        self.assertEqual((len(cust), cust[0]["n"], cust[0]["late"]), (1, 5, 75))

    def test_paid_sale_not_in_receivables(self):
        s = self.invoiced(5)
        services.add_payment(s.pk, self.users["admin"], timezone.localdate(), s.total, "transfer")
        self.assertEqual(ar.items(), [])

    def test_reminder_days(self):
        self.assertEqual([ar.remind_today(d) for d in (-4, -3, 0, 1, 7, 14, 15)],
                         [False, True, True, False, True, True, False])

    def test_reminders_scope_and_bell(self):
        self.invoiced(0)                                            # hari H → diingatkan
        self.invoiced(1)                                            # telat 1 hari → tidak hari ini
        other = User.objects.create_user(username="sales2", password=PASSWORD, branch=self.sby)
        other.groups.add(Group.objects.get(name="sales"))
        self.invoiced(7, user=other)                                # milik sales lain
        self.assertEqual(ar.reminder_count(self.users["sales"]), 1)
        self.assertEqual(len(ar.reminders(self.users["sales"])), 2)  # transaksinya sendiri saja
        self.assertEqual(ar.reminder_count(self.users["admin"]), 2)  # admin: semua
        self.assertEqual(ar.reminder_count(self.users["gudang"]), 0)
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("reminders"))
        self.assertContains(r, "Jatuh tempo hari ini")
        self.assertContains(r, 'class="bell-badge">1<')
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("reminders")).status_code, 200)

    def test_branch_scope(self):
        jkt = Branch.objects.get(code="JKT")
        self.invoiced(5)
        u = User.objects.create_user(username="finjkt", password=PASSWORD, branch=jkt)
        u.groups.add(Group.objects.get(name="finance"))
        self.client.login(username="finjkt", password=PASSWORD)
        r = self.client.get(reverse("receivable_list"))
        self.assertEqual(r.context["custs"], [])
        r = self.client.get(reverse("customer_detail", args=[self.customer.pk]))
        self.assertEqual(r.context["ar_rows"], [])
        self.assertEqual(r.context["page"].paginator.count, 0)

    def test_pages_and_exports(self):
        s = self.invoiced(40)
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("receivable_list"))
        self.assertContains(r, self.customer.name)
        wb = load_workbook(io.BytesIO(self.client.get(reverse("receivable_list"), {"export": "xlsx"}).content))
        self.assertEqual(wb.sheetnames, ["Piutang per pelanggan", "Rincian"])
        self.assertEqual(wb["Rincian"]["F2"].value, 40)
        d = self.client.get(reverse("customer_detail", args=[self.customer.pk]))
        self.assertContains(d, "Kartu piutang")
        self.assertContains(d, "Telat 40 hari")
        ws = load_workbook(io.BytesIO(self.client.get(reverse("customer_statement", args=[self.customer.pk]),
                                                      {"fmt": "xlsx"}).content)).active
        self.assertEqual((ws["A2"].value, ws["I2"].value), (s.invoice.number, 1000000))
        rows, tot = ar.statement(self.customer, s.__class__.objects.all())
        html = render_to_string("sales/statement.html", {"c": self.customer, "rows": rows, "tot": tot,
                                                         "buckets": ar.BUCKETS, "today": timezone.localdate(),
                                                         "co": None})
        self.assertIn("STATEMENT OF ACCOUNT", html)
        self.assertIn(s.invoice.number, html)
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("receivable_list")).status_code, 403)
