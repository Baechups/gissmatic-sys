import datetime as dt
import io
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from core.tests_base import PASSWORD, Fixtures


def sig_png(bg=(255, 255, 255)):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (400, 160), bg)
    d = ImageDraw.Draw(im)
    d.line((30, 120, 120, 30, 200, 130, 330, 40), fill=(10, 10, 80), width=6)
    buf = io.BytesIO(); im.save(buf, "PNG")
    return SimpleUploadedFile("ttd.png", buf.getvalue(), content_type="image/png")


class SignatureTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_profile_upload_makes_transparent_png(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("profile"), {"signature_title": "Automation Division.", "signature": sig_png()})
        self.assertEqual(r.status_code, 302)
        u = self.users["sales"]; u.refresh_from_db()
        self.assertTrue(u.signature_data.startswith("data:image/png;base64,"))
        import base64
        from PIL import Image
        im = Image.open(io.BytesIO(base64.b64decode(u.signature_data.split(",", 1)[1])))
        self.assertEqual(im.mode, "RGBA")
        self.assertEqual(im.getpixel((0, 0))[3], 0)  # latar transparan & sudah dipangkas
        r = self.client.post(reverse("profile"), {"signature_title": "", "remove_signature": "on"})
        u.refresh_from_db(); self.assertEqual(u.signature_data, "")

    def test_rejects_non_image(self):
        self.client.login(username="sales", password=PASSWORD)
        bad = SimpleUploadedFile("x.png", b"bukan gambar", content_type="image/png")
        r = self.client.post(reverse("profile"), {"signature": bad})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "bukan gambar yang valid")

    def test_admin_can_set_user_signature(self):
        self.client.login(username="owner", password=PASSWORD)
        u = self.users["sales"]
        r = self.client.post(reverse("user_edit", args=[u.pk]), {
            "username": u.username, "full_name": "Putri", "roles": ["sales"], "is_active": "on",
            "sales_code": "c", "signature_title": "Automation Division.", "signature": sig_png()})
        self.assertEqual(r.status_code, 302)
        u.refresh_from_db()
        self.assertEqual(u.sales_code, "C"); self.assertTrue(u.signature_data)

    def test_signature_on_quotation_and_invoice_and_frozen(self):
        from invoicing.services import create_invoice
        from quotations import services as qs
        from sales import services as ss
        u = self.users["sales"]
        from accounts.signature import process_signature
        u.signature_data = process_signature(sig_png()); u.full_name = "Putri"; u.save()
        q, _ = qs.save_quotation(u, {"date": dt.date(2026, 10, 22), "customer": self.customer, "customer_name": "X",
                                     "subject": "Quotation", "brand": "SIEMENS", "intro": "x", "city": "Surabaya",
                                     "signer_name": "Putri", "use_signature": True},
                                 [{"product": self.product, "type_code": "PLC-1", "qty": 1, "unit_price": 100}])
        self.assertEqual(q.signature_data, u.signature_data)
        s, _ = ss.save_draft(u, {"date": dt.date(2026, 10, 1), "customer": self.customer, "warehouse": self.gsby},
                             [{"product": self.product, "qty": 1, "unit_price": Decimal("1000"), "discount_percent": 0}])
        ss.confirm_sale(s.pk, u)
        inv, _ = create_invoice(s.pk, u, dt.date(2026, 10, 5), tax_enabled=False)
        old_sig = u.signature_data
        u.signature_data = ""; u.save()   # ganti/hapus tanda tangan setelahnya
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(r, old_sig[:60])
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, old_sig[:60])
        self.assertEqual(self.client.get(reverse("invoice_xlsx", args=[inv.pk])).content[:2], b"PK")
        self.assertEqual(self.client.get(reverse("quotation_pdf", args=[q.pk])).content[:4], b"%PDF")
        # tanpa tanda tangan bila dimatikan
        q2, _ = qs.save_quotation(u, {"date": dt.date(2026, 10, 22), "customer": self.customer, "customer_name": "X",
                                      "subject": "Q", "brand": "S", "intro": "x", "city": "Surabaya", "signer_name": "P",
                                      "use_signature": False},
                                  [{"product": None, "type_code": "X", "qty": 1, "unit_price": 1}])
        self.assertEqual(q2.signature_data, "")

    def test_signature_not_public(self):
        self.client.logout()
        r = self.client.get(reverse("profile"))
        self.assertEqual(r.status_code, 302)


def stamp_png():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (300, 300), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.ellipse((20, 20, 280, 280), outline=(30, 60, 200), width=10)
    buf = io.BytesIO(); im.save(buf, "PNG")
    return SimpleUploadedFile("stempel.png", buf.getvalue(), content_type="image/png")


class StampTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def qheader(self, **kw):
        h = {"date": dt.date(2026, 10, 22), "customer": self.customer, "customer_name": "X", "subject": "Quotation",
             "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "Putri"}
        h.update(kw)
        return h

    def set_stamp(self):
        from accounts.signature import process_stamp
        from core.models import CompanySetting
        co = CompanySetting.get(); co.stamp_data = process_stamp(stamp_png()); co.save()
        return co

    def test_owner_uploads_and_removes_stamp(self):
        from core.models import CompanySetting
        self.client.login(username="owner", password=PASSWORD)
        co = CompanySetting.get()
        data = {"name": co.name, "quotation_next_number": 1578, "quotation_city": "Singapore", "eur_rate": 17300, "price_factor": 1, "price_round_to": 1000, "warranty_months": 12, "price_level_step": 5, "default_price_up": 0, "default_price_level": 1, "default_price_minus": 0, "stamp": stamp_png()}
        r = self.client.post(reverse("company_settings"), data)
        self.assertEqual(r.status_code, 302)
        co.refresh_from_db(); self.assertTrue(co.stamp_data.startswith("data:image/png;base64,"))
        data = {"name": co.name, "quotation_next_number": 1578, "quotation_city": "Singapore", "eur_rate": 17300, "price_factor": 1, "price_round_to": 1000, "warranty_months": 12, "price_level_step": 5, "default_price_up": 0, "default_price_level": 1, "default_price_minus": 0, "remove_stamp": "on"}
        self.client.post(reverse("company_settings"), data)
        co.refresh_from_db(); self.assertEqual(co.stamp_data, "")

    def test_admin_cannot_change_company_settings(self):
        self.client.login(username="admin", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("company_settings")).status_code, 403)

    def test_stamp_on_quotation_and_invoice_frozen(self):
        from core.exceptions import BusinessError
        from invoicing.services import create_invoice
        from quotations import services as qs
        from sales import services as ss
        u = self.users["sales"]
        with self.assertRaises(BusinessError):   # belum ada stempel
            qs.save_quotation(u, self.qheader(use_stamp=True), [{"product": None, "type_code": "X", "qty": 1, "unit_price": 1}])
        co = self.set_stamp()
        q, _ = qs.save_quotation(u, self.qheader(use_stamp=True), [{"product": None, "type_code": "X", "qty": 1, "unit_price": 1}])
        self.assertEqual(q.stamp_data, co.stamp_data)
        q2, _ = qs.save_quotation(u, self.qheader(use_stamp=False), [{"product": None, "type_code": "X", "qty": 1, "unit_price": 1}])
        self.assertEqual(q2.stamp_data, "")
        s, _ = ss.save_draft(u, {"date": dt.date(2026, 10, 1), "customer": self.customer, "warehouse": self.gsby},
                             [{"product": self.product, "qty": 1, "unit_price": Decimal("1000"), "discount_percent": 0}])
        ss.confirm_sale(s.pk, u)
        inv, _ = create_invoice(s.pk, u, dt.date(2026, 10, 5), tax_enabled=False, use_stamp=True)
        old = co.stamp_data
        co.stamp_data = ""; co.save()        # stempel dihapus/diganti kemudian
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(r, 'class="co-stamp"'); self.assertContains(r, old[:60])
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, old[:60])
        self.assertEqual(self.client.get(reverse("invoice_xlsx", args=[inv.pk])).content[:2], b"PK")
        self.assertEqual(self.client.get(reverse("quotation_pdf", args=[q.pk])).content[:4], b"%PDF")

    def test_stamp_checkbox_shown_only_when_available(self):
        self.client.login(username="sales", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("quotation_create")), "use_stamp")
        self.set_stamp()
        self.assertContains(self.client.get(reverse("quotation_create")), "use_stamp")

    def test_role_without_permission_rejected(self):
        from core.exceptions import BusinessError
        from quotations.services import stamp_for
        self.set_stamp()
        with self.assertRaises(BusinessError):
            stamp_for(self.users["gudang"])
        self.assertTrue(stamp_for(self.users["admin"]))


class LoginGuardTests(Fixtures, TestCase):
    """v1.10.26: kunci sementara setelah salah kata sandi berulang + larangan indeks mesin pencari."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def attempt(self, username, password, ip="203.0.113.5"):
        return self.client.post(reverse("login"), {"username": username, "password": password}, REMOTE_ADDR=ip)

    def test_username_locked_after_5_failures(self):
        from core.models import AuditLog
        for _ in range(5):
            self.assertEqual(self.attempt("sales", "salah-sekali").status_code, 200)
        self.assertEqual(AuditLog.objects.filter(action="pengguna.gagal_masuk", username="sales").count(), 5)
        r = self.attempt("Sales", PASSWORD)                     # kata sandi benar pun ditolak selama dikunci
        self.assertEqual(r.status_code, 429)
        self.assertContains(r, "Terlalu banyak percobaan", status_code=429)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.attempt("owner", PASSWORD, ip="203.0.113.9").status_code, 302)   # user lain tidak ikut

    def test_lock_expires_and_success_resets_count(self):
        from datetime import timedelta
        from django.utils import timezone
        from core.models import AuditLog
        for _ in range(5):
            self.attempt("gudang", "salah")
        AuditLog.objects.filter(action="pengguna.gagal_masuk").update(created_at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.attempt("gudang", PASSWORD).status_code, 302)   # sudah lewat 15 menit
        self.client.logout()
        for _ in range(4):
            self.attempt("gudang", "salah")
        self.assertEqual(self.attempt("gudang", PASSWORD).status_code, 302)   # 4 salah lalu benar → boleh
        self.client.logout()
        self.attempt("gudang", "salah")
        self.assertEqual(self.attempt("gudang", PASSWORD).status_code, 302)   # hitungan mulai lagi setelah berhasil

    def test_ip_blocked_after_20_failures(self):
        for i in range(20):
            self.attempt(f"tebak{i}", "x", ip="198.51.100.7")
        self.assertEqual(self.attempt("owner", PASSWORD, ip="198.51.100.7").status_code, 429)
        self.assertEqual(self.attempt("owner", PASSWORD, ip="198.51.100.8").status_code, 302)

    def test_robots_and_noindex(self):
        r = self.client.get("/robots.txt")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content.decode(), "User-agent: *\nDisallow: /\n")
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        r = self.client.get(reverse("login"))
        self.assertEqual(r["X-Robots-Tag"], "noindex, nofollow")
        self.assertContains(r, '<meta name="robots" content="noindex, nofollow">')
        self.assertEqual(self.client.get("/").get("X-Robots-Tag"), "noindex, nofollow")   # redirect ke login juga
