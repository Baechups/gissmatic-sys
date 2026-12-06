"""Pengingat follow up penawaran: H-1 & hari terakhir validity."""
import datetime as dt

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.tests_base import PASSWORD, Fixtures

from . import followup, services
from .models import Quotation


class FollowupTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.sales2 = User.objects.create_user(username="sales2", password=PASSWORD, branch=cls.sby, sales_code="B")
        cls.sales2.groups.add(Group.objects.get(name="sales"))

    def make(self, user, days_ago, validity="3 (tiga) hari.", code="C", **kw):
        h = {"date": timezone.localdate() - dt.timedelta(days=days_ago), "customer": self.customer,
             "customer_name": "PT X", "attn": "Ibu Ida", "phone": "0812", "subject": "Quotation", "brand": "SIEMENS",
             "intro": "x", "city": "Surabaya", "signer_name": "X", "validity": validity}
        q, _ = services.save_quotation(user, h, [{"product": None, "type_code": "X1", "qty": 1, "unit_price": 100}],
                                       sales_code=code)
        if kw:
            Quotation.objects.filter(pk=q.pk).update(**kw)
            q.refresh_from_db()
        return q

    def test_validity_days(self):
        self.assertEqual(followup.validity_days("3 (tiga) hari."), 3)
        self.assertEqual(followup.validity_days("Validity : 14 days"), 14)
        self.assertEqual(followup.validity_days("1 minggu"), 7)
        self.assertIsNone(followup.validity_days(""))
        self.assertIsNone(followup.validity_days("selama persediaan masih ada"))

    def test_due_rules_and_visibility(self):
        sales = self.users["sales"]
        besok = self.make(sales, 2)                 # berlaku s/d besok (H-1)
        hari_ini = self.make(sales, 3)              # habis hari ini
        self.make(sales, 0)                         # masih 3 hari
        self.make(sales, 5)                         # sudah lewat
        self.make(sales, 2, status=Quotation.ACCEPTED)   # sudah disetujui
        self.make(sales, 2, validity="")            # tanpa validity
        lain = self.make(self.sales2, 2, code="B")  # milik sales lain
        self.assertEqual([q.pk for q in followup.due(sales)], [hari_ini.pk, besok.pk])
        self.assertEqual([q.followup for q in followup.due(sales)], ["hari_ini", "besok"])
        self.assertEqual({q.pk for q in followup.due(self.users["owner"])}, {besok.pk, hari_ini.pk, lain.pk})
        self.assertEqual(followup.counts(sales), {"item": 2, "project": 0})

        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual([q.pk for q in r.context["followups"]], [hari_ini.pk, besok.pk])
        self.assertContains(r, "Penawaran perlu follow up")
        self.assertContains(r, 'class="nav-badge"')
        r = self.client.get(reverse("quotation_list"), {"followup": "1"})
        # v1.9.85: filter daftar menampilkan semua penawaran cabang (termasuk milik user lain); badge tetap pribadi
        self.assertEqual({q.pk for q in r.context["page"]}, {besok.pk, hari_ini.pk, lain.pk})
        self.assertContains(r, "besok")
        r = self.client.get(reverse("quotation_list"))
        self.assertEqual(r.context["page"].paginator.count, 7)   # tanpa filter: semua tetap tampil

    def test_no_badge_when_nothing_due(self):
        self.make(self.users["sales"], 0)
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("dashboard"))
        self.assertNotContains(r, 'class="nav-badge"')
        self.assertNotContains(r, 'followup-card')     # v1.10.65: kartu tidak tampil (tetap ada di pilihan widget)
