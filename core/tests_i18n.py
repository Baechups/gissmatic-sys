"""Tampilan bahasa Inggris per user (core/i18n.py): v1.10.112 kerangka + menu/dashboard, v1.10.113 seluruh halaman."""
import re
import subprocess
import sys

from django.conf import settings
from django.template import Context, Template
from django.template.loader import get_template
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import translation
from django.utils.safestring import mark_safe

from core import i18n

from . import tests_authz
from .tests_base import PASSWORD, Fixtures

TEMPLATES = settings.BASE_DIR / "templates"


class TranslateSourceTests(SimpleTestCase):
    def tr(self, src):
        with translation.override("en"):
            return i18n.translate_source(src)

    def test_text_attributes_and_variables(self):
        self.assertEqual(self.tr('<a class="top" title="Notifikasi" href="{% url \'x\' %}"> Penawaran{% if n %}<b>{{ n }}</b>{% endif %}</a>'),
                         '<a class="top" title="Notifications" href="{% url \'x\' %}"> Quotation{% if n %}<b>{{ n|tr }}</b>{% endif %}</a>')
        with translation.override("en"):                       # menu (base.html): jamak; halaman lain: tunggal
            self.assertEqual(i18n.translate_source("<b>Pelanggan</b>", ctx="menu"), "<b>Customers</b>")
            self.assertEqual(i18n.translate_source("<b>Pelanggan</b>"), "<b>Customer</b>")

    def test_tag_spanning_template_tags_is_not_text(self):
        src = '<a href="{% url \'x\' %}" class="{% if a %}Penjualan{% endif %}" data-x="{{ v }}">Penjualan</a>'
        self.assertEqual(self.tr(src), src.replace(">Penjualan<", ">Sales<"))

    def test_script_style_textarea_and_unknown_text_untouched(self):
        for src in ('<script>var a = "Penjualan", b = {{ v }};</script>', "<style>.Penjualan { color: red }</style>",
                    '<textarea name="n">{{ form.notes.value }}</textarea>', "{# Penjualan #}",
                    "<p>Teks yang belum diterjemahkan</p>", "{% blocktrans %}Penjualan {{ n }}{% endblocktrans %}",
                    '<input value="{{ v }}">', "{{ block.super }}", "{{ v|escapejs }}"):
            self.assertEqual(self.tr(src), src)
        self.assertEqual(self.tr("<script>x</script><b>Penjualan</b>"), "<script>x</script><b>Sales</b>")
        self.assertEqual(self.tr("<td>{{ s.get_status_display }}</td>"), "<td>{{ s.get_status_display|tr }}</td>")

    def test_tr_filter_translates_only_known_system_text(self):
        def show(value):
            return Template("{{ v|tr }}").render(Context({"v": value}))
        self.assertEqual(show("Lunas"), "Lunas")                              # bahasa Indonesia: tidak diubah
        with translation.override("en"):
            self.assertEqual(show("Lunas"), "Paid")
            self.assertEqual(show("PT Maju <Jaya> & Rekan"), "PT Maju &lt;Jaya&gt; &amp; Rekan")   # data user: apa adanya
            self.assertEqual(show("3 Desember 2026"), "3 December 2026")      # tanggal panjang (tgl_panjang)
            self.assertEqual(show("12 Mei 2026"), "12 May 2026")
            for data in ("CV Mitra Teknik Contoh", "Bayar listrik kantor", "Kabel NYY 4x10 (dari gudang lama)"):
                self.assertEqual(show(data), data)                            # data ketikan user tidak ditulis ulang
            self.assertEqual(show(12500), "12500")
            self.assertEqual(show(None), "None")

    def test_patterns_only_for_system_message_variables(self):
        with translation.override("en"):
            self.assertEqual(i18n.translate_source("<p>{{ m }}</p><b>{{ c.name }}</b><i>{{ form.x.error }}</i>"),
                             '<p>{{ m|tr:"p" }}</p><b>{{ c.name|tr }}</b><i>{{ form.x.error|tr:"p" }}</i>')
            msg = "Pelanggan PT Maju dihapus."
            self.assertEqual(Template("{{ v|tr }}").render(Context({"v": msg})), msg)
            self.assertEqual(Template('{{ v|tr:"p" }}').render(Context({"v": msg})), "Customer PT Maju deleted.")
            self.assertEqual(i18n.translate_source('<textarea name="t" placeholder="Tulis pesan…">{{ v }}</textarea>'),
                             '<textarea name="t" placeholder="Write a message…">{{ v }}</textarea>')

    def test_widget_html_translates_options_but_never_values(self):
        html = mark_safe('<select name="s"><option value="Lunas" selected>Lunas</option></select>'
                         '<input name="q" value="Lunas" placeholder="Cari menu"><textarea name="n">Lunas</textarea>')
        with translation.override("en"):
            out = Template("{{ v|tr }}").render(Context({"v": html}))
        self.assertEqual(out, '<select name="s"><option value="Lunas" selected>Paid</option></select>'
                              '<input name="q" value="Lunas" placeholder="Search menu"><textarea name="n">Lunas</textarea>')

    def test_patterns_keep_placeholders(self):
        """Tiap msgid berisi {} harus memakai {0}…{n-1} masing-masing tepat sekali di terjemahannya."""
        sys.path.insert(0, str(settings.BASE_DIR / "scripts"))
        import po2mo
        cat = po2mo.parse((settings.BASE_DIR / "locale" / "en" / "LC_MESSAGES" / "django.po").read_text(encoding="utf-8"))
        bad = [k for k, v in cat.items() if "{}" in k
               and sorted(int(x) for x in re.findall(r"\{(\d+)\}", v)) != list(range(k.count("{}")))]
        self.assertEqual(bad, [])

    def test_catalog_is_compiled(self):
        r = subprocess.run([sys.executable, str(settings.BASE_DIR / "scripts" / "po2mo.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)


class DocumentsStayIndonesianTests(SimpleTestCase):
    """Dokumen untuk pelanggan/supplier tidak pernah diterjemahkan."""

    def test_document_templates_are_listed_and_closed_under_include(self):
        names = [p.relative_to(TEMPLATES).as_posix() for p in TEMPLATES.rglob("*.html")]
        for name in names:
            base = name.rsplit("/", 1)[-1]
            if base in ("document.html", "pdf.html", "export_pdf.html", "statement.html") or "berita_acara" in base \
                    or base.endswith("_document.html"):
                self.assertIn(name, i18n.DOCUMENTS, name)
        for name in i18n.DOCUMENTS:
            src = (TEMPLATES / name).read_text(encoding="utf-8")
            for inc in re.findall(r'{%\s*include\s+"([^"]+)"', src):
                self.assertIn(inc, i18n.DOCUMENTS, f"{name} menyertakan {inc}")
            self.assertNotIn("extends", src[:200], name)

    def test_document_source_is_identical_in_english(self):
        for name in sorted(i18n.DOCUMENTS):
            with translation.override("en"):
                en = get_template(name).template.source
            self.assertEqual(en, (TEMPLATES / name).read_text(encoding="utf-8"), name)
            self.assertNotIn("|tr }}", en, name)


class EnglishOnlyTests(Fixtures, TestCase):
    """Tampilan satu bahasa (Inggris, settings.UI_LANGUAGE) untuk semua user — tanpa tombol ganti bahasa."""

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    @override_settings(UI_LANGUAGE="en")
    def test_pages_are_english_and_keep_number_format(self):
        r = self.client.get(reverse("login"))
        self.assertContains(r, "Sign in to your account")
        self.assertContains(r, "Username")
        r = self.client.post(reverse("login"), {"username": "owner", "password": "salah-sandi"})
        self.assertContains(r, "Incorrect username or password.")
        for role in ("owner", "admin"):
            self.client.login(username=role, password=PASSWORD)
            r = self.client.get(reverse("dashboard"))
            for text in ("Sales this month", "Payments received", "Receivables", ">Quotations", "Sign out",
                         '<html lang="en">', "window.ERP_T=", "Remove from dashboard", "</svg>Quotation</a>"):
                self.assertContains(r, text)
            self.assertNotContains(r, "Penjualan bulan ini")
            self.assertNotContains(r, "lang-seg")                  # tidak ada tombol ID/EN
        with translation.override("en"):                       # format angka tetap gaya Indonesia
            self.assertEqual(Template("{{ v|floatformat:1 }}").render(Context({"v": 1234.5})), "1234.5")

    def test_production_setting_is_english(self):
        src = (settings.BASE_DIR / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertIn('UI_LANGUAGE = "id" if sys.argv[1:2] == ["test"] else "en"', src)

    @override_settings(UI_LANGUAGE="en")
    def test_guide_is_english(self):
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(reverse("guide"))
        self.assertContains(r, "matches version")
        self.assertNotContains(r, "sesuai versi")


class EnglishCrawlTests(tests_authz.AuthzCrawlTests):
    """Semua halaman dibuka Owner dalam bahasa Inggris: hasilnya (kode status) sama dengan bahasa Indonesia, tidak ada
    galat, dan lembar dokumen pelanggan di layar tetap sama persis."""
    test_guest_is_sent_to_login_everywhere = test_user_without_rights_is_refused_everywhere = None
    test_other_branch_sales_cannot_touch_documents = test_owner_opens_every_page_without_error = None
    test_forms_refuse_post_without_csrf_token = test_html_pages_carry_security_headers = None
    test_next_never_leaves_the_site = test_uploaded_po_file_name_cannot_break_the_header = None

    def crawl(self):
        out = {}
        for route in tests_authz.routes():
            if route.startswith("media/") or any(p in route for p in tests_authz.PDF) or route == "keluar/":
                continue
            hit = self.args_for(route)
            url = self.url(route, hit[1] if hit else 1)
            r = self.client.get(url)
            out[url] = (r.status_code, r.content.decode("utf-8", "replace") if r.status_code == 200
                        and r.get("Content-Type", "").startswith("text/html") else "")
        return out

    def sheet(self, html):
        """Isi <div class="sheet">…</div> (lembar dokumen di halaman layar), sampai </div> pasangannya."""
        start = html.find('<div class="sheet">')
        if start < 0:
            return None
        depth = 0
        for m in re.finditer(r"<div[ >]|</div>", html[start:]):
            depth += 1 if m.group(0) != "</div>" else -1
            if depth == 0:
                return html[start:start + m.end()]
        return None

    def test_every_page_works_in_english_and_documents_are_unchanged(self):
        self.assertTrue(self.client.login(username="owner", password=PASSWORD))
        before = self.crawl()
        with override_settings(UI_LANGUAGE="en"):
            after = self.crawl()
        self.assertEqual({u: s for u, (s, _) in after.items()}, {u: s for u, (s, _) in before.items()})
        self.assertFalse([u for u, (s, _) in after.items() if s >= 500])
        self.assertFalse([u for u, (s, h) in after.items() if h and 'lang="id"' in h])
        pages = [u for u, (s, h) in after.items() if h]
        self.assertGreater(len(pages), 60)
        docs = 0
        for u in pages:
            if self.sheet(before[u][1]) is not None:
                docs += 1
                self.assertEqual(self.sheet(after[u][1]), self.sheet(before[u][1]), u)
        self.assertGreaterEqual(docs, 3)                      # penawaran, invoice, surat jalan
        for u, needle in (("/penjualan/", "Sales Transactions"), ("/penawaran/", "Quotation"),
                          ("/stok/barang/", "Items"), ("/pelanggan/", "Customers")):
            if u in after:
                self.assertIn(needle, after[u][1], u)
