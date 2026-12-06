"""v1.10.87: Up diketik bebas + Up default per sales (Profil saya)."""
from decimal import Decimal

from django import forms
from django.test import TestCase
from django.urls import reverse

from core.models import CompanySetting
from core.tests_base import PASSWORD, Fixtures
from pricing import levels


class UpForm(forms.Form):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        levels.header_fields(self)


class UpPerSalesTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        co = CompanySetting.get()
        co.default_price_up = Decimal("3")
        co.save()

    def test_parse_and_field(self):
        self.assertEqual(levels.parse_up("7,25"), Decimal("7.25"))
        self.assertEqual(levels.parse_up(" 5% "), Decimal("5"))
        self.assertIsNone(levels.parse_up(""))
        for bad in ("abc", "-1", "100.5", "1,234", "NaN"):
            with self.assertRaises(ValueError, msg=bad):
                levels.parse_up(bad)
        f = UpForm({"price_up": "7,25"})
        self.assertTrue(f.is_valid(), f.errors)
        self.assertEqual(f.cleaned_data["price_up"], "7.25")
        f = UpForm({"price_up": "10"})
        self.assertTrue(f.is_valid())
        self.assertEqual(f.cleaned_data["price_up"], "10")          # bukan "1E+1"
        self.assertFalse(UpForm({"price_up": "150"}).is_valid())

    def test_profile_sets_own_up_and_new_documents_use_it(self):
        u = self.users["sales"]
        self.client.login(username="sales", password=PASSWORD)
        # belum diisi → ikut Up perusahaan
        self.assertEqual(levels.user_up(u, CompanySetting.get()), Decimal("3"))
        self.assertContains(self.client.get(reverse("quotation_create")), 'name="price_up" value="3"')
        r = self.client.post(reverse("profile"), {"signature_title": "Automation", "default_price_up": "7,5"})
        self.assertRedirects(r, reverse("profile"))
        u.refresh_from_db()
        self.assertEqual(u.default_price_up, Decimal("7.5"))
        self.assertContains(self.client.get(reverse("profile")), 'value="7,5"')
        self.assertContains(self.client.get(reverse("quotation_create")), 'name="price_up" value="7.5"')
        self.assertContains(self.client.get(reverse("project_create")), 'name="price_up" value="7.5"')
        self.assertContains(self.client.get(reverse("sale_create")), 'name="price_up" value="7.5"')
        # user lain tetap ikut perusahaan
        self.client.login(username="admin", password=PASSWORD)
        self.assertContains(self.client.get(reverse("quotation_create")), 'name="price_up" value="3"')
        # salah ketik ditolak, nilai lama tetap; kosong = ikut perusahaan lagi
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("profile"), {"default_price_up": "abc"})
        self.assertContains(r, "Up harus angka")
        u.refresh_from_db()
        self.assertEqual(u.default_price_up, Decimal("7.5"))
        self.client.post(reverse("profile"), {"default_price_up": ""})
        u.refresh_from_db()
        self.assertIsNone(u.default_price_up)

    def test_price_list_up_typed(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("pricelist"), {"up": "2,5", "level": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'name="up" value="2,5"')
