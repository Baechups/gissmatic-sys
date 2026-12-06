"""v1.10.16: halaman Panduan di web ERP — semua user, bagian untuk perannya ditandai."""
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from accounts.models import User

from . import guide
from .tests_base import Fixtures


class GuidePageTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def page(self, user):
        self.client.force_login(user)
        r = self.client.get(reverse("guide"))
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def mine(self, html):
        return [sid for sid, _ in guide.toc_and_version()[0] if f'href="#{sid}" class="mine"' in html]

    def test_every_role_can_open(self):
        for role, user in self.users.items():
            with self.subTest(role=role):
                html = self.page(user)
                self.assertIn("Panduan ERP", html)
                self.assertIn('<section class="g-sec" id="pengantar">', html)
                self.assertIn('<ol class="flow">', html)

    def test_marker_follows_role(self):
        self.assertEqual(self.mine(self.page(self.users["gudang"])), ["gudang"])
        self.assertEqual(self.mine(self.page(self.users["sales"])), ["sales"])
        self.assertEqual(self.mine(self.page(self.users["admin"])), ["admin-dan-owner"])
        html = self.page(self.users["owner"])
        self.assertEqual(self.mine(html), ["admin-dan-owner"])
        self.assertIn("Anda login sebagai <b>Owner</b>", html)
        self.assertEqual(self.mine(self.page(self.users["karyawan"])), [])

    def test_finance_and_multi_role(self):
        fin = User.objects.create_user(username="fin", password="x", branch=self.sby)
        fin.groups.add(Group.objects.get(name="finance"))
        self.assertEqual(self.mine(self.page(fin)), ["finance-dan-super-finance"])
        multi = User.objects.create_user(username="multi", password="x", branch=self.sby)
        multi.groups.add(Group.objects.get(name="sales"), Group.objects.get(name="gudang"))
        html = self.page(multi)
        self.assertEqual(self.mine(html), ["sales", "gudang"])
        self.assertIn("Anda login sebagai <b>Sales, Gudang</b>", html)

    def test_nav_link_and_login(self):
        self.client.force_login(self.users["karyawan"])
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(f'href="{reverse("guide")}"><svg class="ic"><use href="#i-book"/></svg>Panduan</a>', html)
        self.client.logout()
        r = self.client.get(reverse("guide"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_content_has_toc_and_version(self):
        toc, version = guide.toc_and_version()
        ids = [sid for sid, _ in toc]
        for sid in set(guide.ROLE_SECTION.values()):
            self.assertIn(sid, ids)
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
