"""v1.10.95: uji hak akses menyeluruh — setiap alamat di config/urls.py dicoba oleh
(1) tamu tanpa login, (2) Karyawan tanpa hak apa pun, (3) Sales cabang lain pada dokumen cabang JKT.
Alamat baru otomatis ikut teruji; yang memang terbuka harus didaftarkan terang-terangan di bawah."""
import datetime as dt
from decimal import Decimal as D

from django.test import TestCase
from django.urls import get_resolver
from django.utils import timezone

from core.tests_base import PASSWORD
from core.tests_e2e import E2EMixin

PUBLIC = {"healthz", "robots.txt", "favicon.ico", "masuk/", "sw.js", ".well-known/assetlinks.json"}
# halaman yang memang untuk semua pengguna yang sudah login (tanpa hak khusus)
ANY_USER = {"", "keluar/", "akun/kata-sandi/", "akun/profil/", "dashboard/susunan/", "panduan/",
            "notifikasi/panel/", "notifikasi/jumlah/", "notifikasi/baca-semua/", "notifikasi/<int:pk>/",
            "chat/", "chat/jumlah/", "chat/kirim/", "chat/<int:pk>/hapus/",
            "push/langganan/", "push/berhenti/",        # notifikasi HP milik user itu sendiri (v1.10.97)
            "pengingat/"}       # isi pengingat disaring per hak di dalam halamannya
# cetakan PDF: butuh pustaka WeasyPrint yang tidak ada di mesin uji Windows
PDF = ("pdf", "pelanggan/<int:pk>/piutang/")


def routes():
    return [str(p.pattern) for p in get_resolver().url_patterns]


class AuthzCrawlTests(E2EMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from delivery.services import create_delivery
        from inventory.services import record_opening
        from invoicing.services import create_invoice
        from quotations import services as qs
        from sales import project
        from sales import services as ss
        today = timezone.localdate()
        u = cls.sales_jkt
        record_opening(cls.product, cls.gjkt, D("20"), cls.gudang_jkt)
        hdr = {"date": today, "customer": cls.customer, "customer_name": cls.customer.name, "attn": "Ibu Rina",
               "phone": "", "email": "", "location": "JKT", "lamp": "-", "subject": "Penawaran", "brand": "SIEMENS",
               "intro": "", "price_term": "netto", "payment_term": "30 hari", "payment_note": "", "delivery_term": "Ready",
               "extra_terms": "", "validity": "7 hari", "closing": "", "show_grand_total": True, "city": "Jakarta",
               "signer_name": "Sales", "signer_title": "Sales"}
        cls.q, _ = qs.save_quotation(u, hdr, [{"product": cls.product, "type_code": "PLC-1", "description": "PLC",
                                               "qty": D("2"), "uom": "PC", "unit_price": D("1500000"), "stock_note": "READY"}])
        cls.sale, _ = ss.save_draft(u, {"date": today, "customer": cls.customer, "warehouse": cls.gjkt, "tax_enabled": False,
                                        "customer_po": "PO-J", "notes": ""},
                                    [{"product": cls.product, "qty": D("2"), "unit_price": D("1000000"), "discount_percent": D("0")}])
        ss.confirm_sale(cls.sale.pk, u)
        cls.delivery = create_delivery(cls.gudang_jkt, cls.sale.pk, {"date": today},
                                       [{"sale_line": cls.sale.lines.get(), "qty": D("2"), "serial_numbers": ""}])[0]
        cls.invoice, _ = create_invoice(cls.sale.pk, cls.users["admin"], today, tax_enabled=False, delivery_id=cls.delivery.pk)
        p = ss.add_payment(cls.sale.pk, u, today, D("500000"), "transfer")
        cls.payment = p[0] if isinstance(p, tuple) else p
        cls.ptx, _, _ = project.save_project(
            u, {"customer": cls.customer, "date": today, "warehouse": cls.gjkt, "project_title": "Proyek JKT", "attn": "X",
                "customer_po": "PO-P", "material_value": D("2000000"), "service_value": D("1000000"), "tax_enabled": False,
                "tax_rate": D("11")},
            [{"section": "material", "code": "PLC-1", "name": "PLC Uji", "qty": D("1"), "unit": "PCS", "brand": "S",
              "calc_price": D("2000000")},
             {"section": "service", "code": "", "name": "Jasa", "qty": D("1"), "unit": "lot", "calc_price": D("1000000")}],
            [{"label": "Lunas", "basis": "total", "percent": D("100"), "condition": "PO", "due_days": 14}])
        ss.confirm_sale(cls.ptx.pk, u)
        cls.term = cls.ptx.terms.get()
        project.invoice_term(cls.term.pk, cls.users["admin"], today)

    def args_for(self, route):
        """Isi <int:pk> dll. dengan dokumen cabang JKT yang cocok; None bila alamat bukan dokumen penjualan."""
        m = [("penjualan/<int:pk>/", self.sale.pk), ("pembayaran/<int:pk>/", self.payment.pk),
             ("penawaran/<int:pk>/", self.q.pk), ("transaksi-project/termin/<int:pk>/", self.term.pk),
             ("transaksi-project/<int:pk>/", self.ptx.pk), ("surat-jalan/baru/<int:sale_pk>/", self.sale.pk),
             ("surat-jalan/po-indent/<int:pk>/", self.sale.lines.get().pk), ("surat-jalan/<int:pk>/", self.delivery.pk),
             ("retur/baru/<int:sale_pk>/", self.sale.pk), ("invoice/buat/<int:sale_pk>/", self.sale.pk),
             ("invoice/<int:pk>/", self.invoice.pk)]
        for prefix, pk in m:
            if route.startswith(prefix):
                return prefix, pk
        return None

    def url(self, route, pk=1):
        import re
        out = re.sub(r"<int:\w+>", str(pk), route)
        out = out.replace("<str:kind>", "masuk").replace("<str:book>", "besar").replace("<str:date>", "2026-01-05")
        return "/" + out.replace("<path:path>", "x.png")

    def probe(self, username, wanted, skip, only_docs=False):
        if username:
            self.assertTrue(self.client.login(username=username, password=PASSWORD))
        bad = []
        for route in routes():
            if route in skip or route.startswith("media/"):
                continue
            hit = self.args_for(route)
            if only_docs and not hit:
                continue
            url = self.url(route, hit[1] if hit else 1)
            for method in ("get", "post"):
                r = getattr(self.client, method)(url)
                ok = wanted(r)
                if not ok:
                    bad.append(f"{method.upper()} {url} → {r.status_code} {r.headers.get('Location', '')}")
        return bad

    def test_guest_is_sent_to_login_everywhere(self):
        bad = self.probe(None, lambda r: r.status_code == 302 and r.headers["Location"].startswith("/masuk/?next="), PUBLIC)
        self.assertEqual(bad, [])

    def test_user_without_rights_is_refused_everywhere(self):
        bad = self.probe("karyawan", lambda r: r.status_code in (403, 405), PUBLIC | ANY_USER)
        self.assertEqual(bad, [])

    def test_other_branch_sales_cannot_touch_documents(self):
        bad = self.probe("sales", lambda r: r.status_code in (403, 405), PUBLIC | ANY_USER, only_docs=True)
        self.assertEqual(bad, [])

    def test_owner_opens_every_page_without_error(self):
        """Semua halaman (GET) dibuka Owner dengan dokumen nyata: tidak boleh ada error 500."""
        from django.test import Client
        c = Client(raise_request_exception=False)
        self.assertTrue(c.login(username="owner", password=PASSWORD))
        bad = []
        for route in routes():
            if route.startswith("media/") or route == "keluar/":
                continue
            hit = self.args_for(route)
            url = self.url(route, hit[1] if hit else 1)
            r = c.get(url)
            if r.status_code >= 500 and not any(k in route for k in PDF):
                bad.append(f"GET {url} → {r.status_code}")
            if hit and r.status_code == 404 and not route.endswith("/po/"):      # belum ada file PO yang diunggah
                bad.append(f"GET {url} → 404 (dokumen ada)")
        self.assertEqual(bad, [])


class HardeningTests(E2EMixin, TestCase):
    def test_forms_refuse_post_without_csrf_token(self):
        from django.test import Client
        c = Client(enforce_csrf_checks=True)
        self.assertTrue(c.login(username="owner", password=PASSWORD))
        for url in ("/pelanggan/baru/", "/penjualan/hapus/", "/chat/kirim/", "/pengaturan/pengguna/baru/", "/keluar/"):
            self.assertEqual(c.post(url, {"x": "1"}).status_code, 403, url)
        self.assertEqual(Client(enforce_csrf_checks=True).post("/masuk/", {"username": "owner", "password": PASSWORD}).status_code, 403)

    def test_html_pages_carry_security_headers(self):
        self.client.login(username="owner", password=PASSWORD)
        for url in ("/", "/masuk/"):
            r = self.client.get(url, follow=True)
            csp = r.headers["Content-Security-Policy"]
            for part in ("object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'"):
                self.assertIn(part, csp)
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("Content-Security-Policy", self.client.get("/penjualan/export/?fmt=xlsx").headers)   # unduhan

    def test_next_never_leaves_the_site(self):
        from core.utils import safe_next
        for bad in ("https://jahat.example/", "//jahat.example", "/\\jahat.example", "javascript:alert(1)", "", None,
                    "/\t/jahat.example", "jahat.example"):
            self.assertEqual(safe_next(bad, "/aman/"), "/aman/", bad)
        self.assertEqual(safe_next("/penjualan/?page=2", "/aman/"), "/penjualan/?page=2")
        r = self.client.post("/masuk/?next=https://jahat.example/", {"username": "owner", "password": PASSWORD})
        self.assertEqual(r.headers["Location"], "/")

    def test_uploaded_po_file_name_cannot_break_the_header(self):
        from sales import services as ss
        sale, _ = ss.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                      "warehouse": self.gsby, "tax_enabled": False, "customer_po": "", "notes": ""},
                                [{"product": self.product, "qty": D("1"), "unit_price": D("1000"), "discount_percent": D("0")}])
        from sales.models import SalePOFile
        SalePOFile.store(sale, b"%PDF-1.4", 'po"; x="\\a\r\n.pdf', "application/pdf")
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(f"/penjualan/{sale.pk}/po/")
        self.assertEqual(r.headers["Content-Disposition"], 'inline; filename="po; x=a.pdf"')
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
