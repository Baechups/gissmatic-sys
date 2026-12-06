from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from core.money import compute_line, compute_totals, format_qty, format_rupiah
from core.permissions import can

from .tests_base import PASSWORD, Fixtures


class MoneyTests(TestCase):
    def test_round_half_up_per_line(self):
        gross, disc, total = compute_line(Decimal("3"), Decimal("333.5"), Decimal("0"))
        self.assertEqual(gross, Decimal("1001"))  # 1000.5 → 1001
        gross, disc, total = compute_line(Decimal("1"), Decimal("1000"), Decimal("12.5"))
        self.assertEqual((gross, disc, total), (Decimal("1000"), Decimal("125"), Decimal("875")))

    def test_tax_optional(self):
        lines = [compute_line(Decimal("2"), Decimal("1000000"), Decimal("10"))]
        t = compute_totals(lines, False, Decimal("11"))
        self.assertEqual(t["tax_amount"], 0)
        self.assertEqual(t["total"], Decimal("1800000"))
        t = compute_totals(lines, True, Decimal("11"))
        self.assertEqual(t["tax_amount"], Decimal("198000"))
        self.assertEqual(t["total"], Decimal("1998000"))

    def test_format(self):
        self.assertEqual(format_rupiah(Decimal("1234567.4")), "Rp 1.234.567")
        self.assertEqual(format_qty(Decimal("1.50")), "1,5")
        self.assertEqual(format_qty(Decimal("1200")), "1.200")


class PermissionTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def login(self, role):
        self.client.login(username=role, password=PASSWORD)

    def test_capability_matrix(self):
        u = self.users
        self.assertTrue(can(u["owner"], "settings.company"))
        self.assertFalse(can(u["admin"], "settings.company"))
        self.assertTrue(can(u["admin"], "sales.cancel"))
        self.assertTrue(can(u["sales"], "sales.cancel"))          # v1.10.13
        self.assertFalse(can(u["gudang"], "sales.cancel"))
        self.assertTrue(can(u["sales"], "stock.view"))
        self.assertFalse(can(u["sales"], "stock.manage"))
        self.assertTrue(can(u["gudang"], "stock.manage"))
        self.assertFalse(can(u["gudang"], "sales.manage"))
        self.assertFalse(can(u["karyawan"], "stock.view"))

    def test_anonymous_redirected_to_login(self):
        r = self.client.get(reverse("sale_list"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/masuk/", r["Location"])

    def test_server_side_denials(self):
        cases = [
            ("karyawan", "get", reverse("sale_list")),
            ("karyawan", "get", reverse("product_list")),
            ("gudang", "get", reverse("sale_create")),
            ("gudang", "get", reverse("sales_report")),
            ("sales", "get", reverse("movement_new", args=["in"])),
            ("sales", "get", reverse("user_list")),
            ("admin", "get", reverse("company_settings")),
            ("gudang", "post", reverse("sale_cancel", args=[1])),
            ("sales", "post", reverse("payment_void", args=[1])),
        ]
        for role, method, url in cases:
            with self.subTest(role=role, url=url):
                self.client.logout()
                self.login(role)
                r = getattr(self.client, method)(url)
                self.assertEqual(r.status_code, 403, f"{role} {url}")

    def test_allowed_pages_render(self):
        pages = {
            "owner": ["dashboard", "company_settings", "audit_list", "sales_report", "user_list"],
            "admin": ["dashboard", "user_list", "sale_list"],
            "sales": ["dashboard", "sale_list", "sale_create", "customer_list", "invoice_list", "payment_list",
                      "sales_report", "product_list"],
            "gudang": ["dashboard", "product_list", "movement_list", "low_stock", "category_list"],
            "karyawan": ["dashboard"],
        }
        for role, names in pages.items():
            self.client.logout()
            self.login(role)
            for n in names:
                with self.subTest(role=role, page=n):
                    r = self.client.get(reverse(n))
                    self.assertEqual(r.status_code, 200, f"{role} {n}")

    def test_admin_cannot_grant_owner(self):
        self.login("admin")
        r = self.client.post(reverse("user_create"), {
            "username": "baru", "full_name": "Baru", "roles": ["owner", "sales"], "is_active": "on",
            "password": "SandiBaru-12345"})
        self.assertIn(r.status_code, (200, 302))
        from accounts.models import User
        if User.objects.filter(username="baru").exists():
            self.assertFalse(User.objects.get(username="baru").groups.filter(name="owner").exists())
        r = self.client.get(reverse("user_edit", args=[self.users["owner"].pk]))
        self.assertEqual(r.status_code, 403)


class CheckboxGroupTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_role_checkboxes_not_all_required(self):
        import re
        self.client.login(username="owner", password=PASSWORD)
        for url in [reverse("user_edit", args=[self.users["sales"].pk]), reverse("user_create")]:
            html = self.client.get(url).content.decode()
            boxes = re.findall(r'<input type="checkbox" name="roles"[^>]*>', html)
            self.assertTrue(boxes, url)
            self.assertFalse(any("required" in b for b in boxes), url)

    def test_owner_can_update_own_account_with_partial_roles(self):
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.post(reverse("user_edit", args=[self.users["owner"].pk]), {
            "username": "indra", "full_name": "Indra", "roles": ["owner", "admin", "sales"], "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        self.users["owner"].refresh_from_db()
        self.assertEqual(self.users["owner"].username, "indra")
        r = self.client.post(reverse("user_edit", args=[self.users["owner"].pk]), {
            "username": "indra", "full_name": "Indra", "is_active": "on"})
        self.assertContains(r, "Pilih minimal satu peran.")


class InitSetupTests(TestCase):
    def test_owner_not_recreated_after_rename(self):
        from django.core.management import call_command
        from accounts.models import User
        call_command("init_setup", owner_username="owner", owner_password="SandiAwal-12345", verbosity=0)
        User.objects.filter(username="owner").update(username="indra")
        call_command("init_setup", owner_username="owner", owner_password="SandiAwal-12345", verbosity=0)
        self.assertFalse(User.objects.filter(username="owner").exists())
        self.assertEqual(User.objects.filter(groups__name="owner").count(), 1)


class SafeNextTests(TestCase):
    def test_blocks_external_and_protocol_relative(self):
        from core.utils import safe_next
        self.assertEqual(safe_next("/penawaran/"), "/penawaran/")
        self.assertEqual(safe_next("/absensi/?x=1"), "/absensi/?x=1")
        self.assertEqual(safe_next("//evil.com", "/d/"), "/d/")
        self.assertEqual(safe_next("https://evil.com", "/d/"), "/d/")
        self.assertEqual(safe_next("/\\evil.com", "/d/"), "/d/")
        self.assertEqual(safe_next("", "/d/"), "/d/")
        self.assertEqual(safe_next(None, "/d/"), "/d/")


class DashboardLayoutTests(Fixtures, TestCase):
    """v1.10.23 / v1.10.65: dashboard ringkas, widget dipilih per user (urut, ukuran, tampil) — core/dashlayout.py."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def keys(self, r):
        return [w["key"] for w in r.context["dash_cards"]]

    def post(self, data):
        import json
        return self.client.post(reverse("dashboard_layout"), json.dumps(data), content_type="application/json")

    def test_default_is_compact_and_choices_follow_role(self):
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(self.keys(r), ["penjualan", "pembayaran", "piutang"])
        choices = {w["key"]: w["on"] for w in r.context["dash_choices"]}
        self.assertTrue({"arus", "kpi", "umur", "transaksi", "stok", "kas"} <= set(choices))
        self.assertEqual({k for k, on in choices.items() if on}, {"penjualan", "pembayaran", "piutang"})
        self.assertContains(r, 'id="wpick"')
        self.assertContains(r, 'class="dw-add"')
        self.client.logout()
        self.client.login(username="gudang", password=PASSWORD)          # tanpa hak penjualan: Stok rendah
        r = self.client.get(reverse("dashboard"))
        self.assertIn("stok", self.keys(r))
        self.assertFalse({"penjualan", "arus", "kas"} & {w["key"] for w in r.context["dash_choices"]})

    def test_show_order_size_saved_and_reset(self):
        self.client.login(username="owner", password=PASSWORD)
        before = self.keys(self.client.get(reverse("dashboard")))
        self.assertEqual(self.post({"show": ["stok", "piutang", "zzz", "stok"],
                                    "size": {"stok": 3, "arus": "9"}}).status_code, 200)
        u = self.users["owner"]; u.refresh_from_db()
        self.assertEqual(u.dashboard_layout, {"v": 2, "show": ["stok", "piutang"], "size": {"stok": 3}})
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(self.keys(r), ["stok", "piutang"])   # hanya yang dipilih, sesuai urutan
        self.assertEqual({w["key"]: w["size"] for w in r.context["dash_cards"]}["stok"], 3)
        self.post({"show": []})                                # semua dihapus → kosong, petak Tambah tetap ada
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(self.keys(r), [])
        self.assertContains(r, 'class="dw-add"')
        self.post({"reset": True})
        u.refresh_from_db()
        self.assertEqual(u.dashboard_layout, {})
        self.assertEqual(self.keys(self.client.get(reverse("dashboard"))), before)

    def test_old_layout_falls_back_to_compact_default(self):
        u = self.users["owner"]
        u.dashboard_layout = {"order": ["stok", "arus"], "size": {"arus": 2}, "hidden": ["kpi"]}   # format v1.10.23
        u.save(update_fields=["dashboard_layout"])
        self.client.login(username="owner", password=PASSWORD)
        self.assertEqual(self.keys(self.client.get(reverse("dashboard"))), ["penjualan", "pembayaran", "piutang"])

    def test_cards_follow_role_and_layout_is_per_user(self):
        self.client.login(username="owner", password=PASSWORD)
        self.post({"show": ["stok"]})
        self.client.logout()
        self.client.login(username="gudang", password=PASSWORD)
        ks = self.keys(self.client.get(reverse("dashboard")))
        self.assertIn("stok", ks)
        self.assertFalse({"kpi", "arus", "transaksi", "followup"} & set(ks))   # tanpa hak penjualan
        self.post({"show": ["kpi", "piutang", "stok"], "size": {"stok": 3}})   # widget tanpa hak tetap tidak tampil
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(self.keys(r), ["stok"])
        self.assertNotContains(r, 'id="mx-series"')
        self.assertEqual(self.users["owner"].__class__.objects.get(username="owner").dashboard_layout["show"], ["stok"])

    def test_endpoint_post_only_and_bad_json(self):
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("dashboard_layout")).status_code, 405)
        r = self.client.post(reverse("dashboard_layout"), "{bukan json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.client.logout()
        r = self.post({"order": []})
        self.assertEqual(r.status_code, 302)                  # wajib login
