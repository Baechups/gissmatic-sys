"""Penawaran project multi-panel (v1.10.109): beberapa panel dalam satu penawaran, masing-masing material + jasa +
harga dicetak; grand total = jumlah semua panel. Penawaran satu kelompok (cara lama) tidak berubah."""
import datetime as dt
import io
from decimal import Decimal as D

from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures

from . import autosave, project, services
from .models import Quotation, QuotationLine


def line(desc, panel, section="material", price="1000000", qty="1", **kw):
    return {"product": None, "type_code": kw.pop("type_code", "" if section == "service" else desc[:20]),
            "description": desc, "qty": D(qty), "uom": "PC", "brand": "", "section": section, "stock_note": "",
            "list_price": None, "unit_price": D(price), "panel": panel, **kw}


class PanelTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def header(self, **kw):
        h = {"date": dt.date(2026, 12, 1), "customer": self.customer, "customer_name": "PT. MIXER", "attn": "",
             "cc": "", "phone": "", "email": "", "location": "", "subject": "Penawaran", "intro": "Bersama ini",
             "closing": "", "city": "Surabaya", "signer_name": "Sales", "signer_title": "",
             "project_title": "Retrofit Inverter", "scope": "", "notes": "", "sf_percent": D("2.5"), "round_to": 100000,
             "eur_rate": D("22000"), "price_level": "1", "price_minus": "0", "price_up": "0",
             "material_price": None, "service_price": None, "print_line_prices": False, **project.DEFAULT_TERMS}
        h.update(kw)
        return h

    def rows(self):
        return [line("Sinamics G150", 0, price="500000000"), line("Instalasi inverter", 0, "service", "4000000", "2"),
                line("Kabel NYY 400", 3, price="300000000"), line("Tarik kabel", 3, "service", "6000000")]

    def make(self, panel_rows=None, rows=None):
        panel_rows = panel_rows or [(0, {"name": "Mixer 1"}), (3, {"name": " Mixer   2 ", "service_price": D("7000000")})]
        panels, lines, single = project.normalize_panels(panel_rows, rows or self.rows())
        h = self.header()
        if single:
            h["material_price"], h["service_price"] = single["material_price"], single["service_price"]
        h, lines = project.prepare(h, lines, panels)
        return services.save_quotation(self.users["sales"], h, lines, sales_code="P")[0]

    def test_prices_per_panel_and_grand_total(self):
        q = self.make()
        # usulan per panel: 500 jt × 1,025 = 512,5 jt; 8 jt × 1,025 = 8,2 jt; 300 jt × 1,025 = 307,5 jt; jasa panel 2 diketik
        self.assertEqual(q.panels, [
            {"name": "Mixer 1", "material_price": "512500000.00", "service_price": "8200000.00"},
            {"name": "Mixer 2", "material_price": "307500000.00", "service_price": "7000000.00"}])
        self.assertEqual(list(q.lines.values_list("panel", flat=True)), [0, 0, 1, 1])      # indeks dirapatkan
        self.assertEqual((q.material_price, q.service_price), (D("820000000"), D("15200000")))
        self.assertEqual(q.subtotal, D("835200000"))
        self.assertEqual((q.material_cost, q.service_cost), (D("800000000"), D("14000000")))
        view = project.panel_view(q)
        self.assertEqual([p["total"] for p in view], [D("520700000"), D("314500000")])
        self.assertEqual(sum(p["total"] for p in view), q.project_total)
        self.assertEqual([l.description for l in view[1]["svc_lines"]], ["Tarik kabel"])

    def test_rounding_is_per_panel(self):
        q = self.make(rows=[line("A", 0, price="1010000"), line("B", 3, price="1010000")])
        # per panel: 1.035.250 → 1.100.000; dijumlah 2.200.000 (sekali bulat dari total = 2.100.000)
        self.assertEqual(q.material_price, D("2200000"))

    def test_normalize(self):
        rows = self.rows()
        # panel dihapus → barisnya ikut terbuang; sisa satu panel bernama tetap multi-panel
        panels, lines, single = project.normalize_panels([(3, {"name": "Mixer 2"})], rows)
        self.assertEqual(([p["name"] for p in panels], [l["panel"] for l in lines], single), (["Mixer 2"], [0, 0], None))
        # satu panel tanpa nama = cara lama; harga panel dikembalikan
        panels, lines, single = project.normalize_panels([(0, {"name": "", "material_price": D("9")})], rows[:2])
        self.assertEqual((panels, [l["panel"] for l in lines], single["material_price"]), ([], [None, None], D("9")))
        # panel tanpa baris dibuang; baris tanpa panel masuk panel pertama
        panels, lines, _ = project.normalize_panels([(0, {"name": "A"}), (1, {"name": "Kosong"})], [line("X", None)])
        self.assertEqual(([p["name"] for p in panels], lines[0]["panel"]), (["A"], 0))
        # komponen set ikut panel baris setnya
        parts = [line("Set", 3), dict(line("Komponen", 0), per_set=D("2"))]
        _, lines, _ = project.normalize_panels([(0, {"name": "A"}), (3, {"name": "B"})], [line("X", 0)] + parts)
        self.assertEqual([l["panel"] for l in lines], [0, 1, 1])
        for bad, msg in (([(0, {"name": ""}), (3, {"name": "B"})], "isi nama panel"),
                         ([(0, {"name": "Mixer"}), (3, {"name": "mixer"})], "dipakai dua kali")):
            with self.assertRaises(BusinessError) as e:
                project.normalize_panels(bad, rows)
            self.assertIn(msg, e.exception.message)

    def test_single_group_unchanged(self):
        panels, lines, single = project.normalize_panels([(0, {"name": ""})], [line("A", 0, price="1010000")])
        h, lines = project.prepare(self.header(), lines, panels)
        q = services.save_quotation(self.users["sales"], h, lines)[0]
        self.assertEqual((q.panels, q.lines.get().panel, q.material_price), ([], None, D("1100000")))
        self.assertEqual(project.panel_view(q), [])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_detail", args=[q.pk]))
        self.assertContains(r, "Grand Total")
        self.assertNotContains(r, 'class="panel-title')

    def test_documents(self):
        q = self.make()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_detail", args=[q.pk]))
        for text in ("Mixer 1", "Engineering Fee", "Total Mixer 2", "S$ 520,700,000.00", "S$ 314,500,000.00",
                     "S$ 835,200,000.00", "<th style=\"width:24%\">Type</th>"):
            self.assertContains(r, text)
        self.assertNotContains(r, "STOCK")
        self.assertEqual(r.content.decode().count("Grand Total"), 1)
        pdf = self.client.get(reverse("project_pdf", args=[q.pk]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(self.client.get(reverse("project_xlsx", args=[q.pk])).content)).active
        col_b = [r[1] for r in ws.iter_rows(values_only=True)]
        col_a = [r[0] for r in ws.iter_rows(values_only=True)]
        self.assertIn("Mixer 2 — B. JASA / ENGINEERING", col_a)
        self.assertNotIn("A. MATERIAL", col_a)
        self.assertIn("Mixer 1 — Material", col_b)
        self.assertIn("Grand total", col_b)

    def test_revise_keeps_panels(self):
        q = self.make()
        r = services.revise(q.pk, self.users["sales"])
        self.assertEqual(r.panels, q.panels)
        self.assertEqual(list(r.lines.values_list("panel", flat=True)), [0, 0, 1, 1])
        self.assertEqual(r.subtotal, q.subtotal)

    def post_data(self, **kw):
        d = {"number": "", "number_auto": "", "date": "2026-12-01", "customer": self.customer.pk, "customer_name": "",
             "attn": "", "cc": "", "location": "", "phone": "", "email": "", "subject": "Penawaran",
             "intro": "Bersama ini", "project_title": "Retrofit", "scope": "", "notes": "", "eur_rate": "22000",
             "price_level": "1", "price_minus": "0", "price_up": "0", "sf_percent": "2.5", "round_to": "100000",
             "price_term": "netto", "delivery_term": "", "payment_term": "", "payment_note": "", "extra_terms": "",
             "validity": "3 hari", "closing": "", "city": "Surabaya", "signer_name": "Sales", "signer_title": "",
             "sales_code": "P", "token": "",
             "panels-TOTAL_FORMS": "2", "panels-INITIAL_FORMS": "0", "panels-MIN_NUM_FORMS": "0",
             "panels-MAX_NUM_FORMS": "1000",
             "panels-0-name": "Mixer 1", "panels-0-material_price": "", "panels-0-service_price": "",
             "panels-1-name": "Mixer 2", "panels-1-material_price": "5000000", "panels-1-service_price": "",
             "lines-TOTAL_FORMS": "3", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0",
             "lines-MAX_NUM_FORMS": "1000"}
        for i, (sec, desc, price, panel) in enumerate((("material", "Inverter", "2000000", "0"),
                                                       ("service", "Instalasi", "1000000", "0"),
                                                       ("material", "Kabel", "4000000", "1"))):
            d.update({f"lines-{i}-section": sec, f"lines-{i}-type_code": "", f"lines-{i}-product": "",
                      f"lines-{i}-description": desc, f"lines-{i}-qty": "1", f"lines-{i}-uom": "PC",
                      f"lines-{i}-brand": "", f"lines-{i}-list_currency": "SGD", f"lines-{i}-list_price": "",
                      f"lines-{i}-price_level": "", f"lines-{i}-price_factor": "", f"lines-{i}-unit_price": price,
                      f"lines-{i}-stock_note": "", f"lines-{i}-panel": panel})
        d.update(kw)
        return d

    def test_form_create_and_edit(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("project_create"))
        self.assertContains(r, "+ Tambah panel")
        self.assertContains(r, 'name="panels-0-name"')
        r = self.client.post(reverse("project_create"), self.post_data())
        q = Quotation.objects.get(kind=Quotation.PROJECT)
        self.assertRedirects(r, reverse("project_detail", args=[q.pk]))
        self.assertEqual(q.panels, [{"name": "Mixer 1", "material_price": "2100000.00", "service_price": "1100000.00"},
                                    {"name": "Mixer 2", "material_price": "5000000.00", "service_price": "0.00"}])
        self.assertEqual(list(q.lines.values_list("description", "panel")),
                         [("Inverter", 0), ("Instalasi", 0), ("Kabel", 1)])
        self.assertEqual(q.subtotal, D("8200000"))
        r = self.client.get(reverse("project_form", args=[q.pk]))
        self.assertContains(r, 'value="Mixer 2"')
        self.assertContains(r, 'name="panels-1-material_price" value="5000000"')
        self.assertEqual(r.context["blocks"][1]["mat_forms"][0]["description"].value(), "Kabel")
        # panel 1 dihapus (barisnya ikut ditandai hapus oleh form) → sisa satu panel bernama
        # INITIAL_FORMS = jumlah baris tersimpan, seperti yang dikirim form asli (baris tak berubah tidak boleh hilang)
        edit = self.post_data(**{"panels-0-DELETE": "on", "lines-0-DELETE": "on", "lines-1-DELETE": "on",
                                 "lines-INITIAL_FORMS": "3"})
        self.client.post(reverse("project_form", args=[q.pk]), edit)
        q.refresh_from_db()
        self.assertEqual([p["name"] for p in q.panels], ["Mixer 2"])
        self.assertEqual(list(q.lines.values_list("description", "panel")), [("Kabel", 0)])
        # nama panel kosong saat lebih dari satu panel → ditolak, tidak ada yang berubah
        r = self.client.post(reverse("project_form", args=[q.pk]), self.post_data(**{"panels-0-name": ""}))
        self.assertContains(r, "isi nama panel")
        self.assertEqual(Quotation.objects.get(pk=q.pk).subtotal, D("5000000"))

    def test_form_single_unnamed_panel_is_old_mode(self):
        self.client.login(username="sales", password=PASSWORD)
        d = self.post_data(**{"panels-TOTAL_FORMS": "1", "panels-0-name": "", "panels-0-material_price": "7000000",
                              "lines-2-panel": "0"})
        self.client.post(reverse("project_create"), d)
        q = Quotation.objects.get(kind=Quotation.PROJECT)
        self.assertEqual((q.panels, q.material_price, q.service_price), ([], D("7000000"), D("1100000")))
        self.assertEqual(set(q.lines.values_list("panel", flat=True)), {None})
        r = self.client.get(reverse("project_form", args=[q.pk]))
        self.assertContains(r, 'name="panels-0-material_price" value="7000000"')

    def test_autosave_restores_panels(self):
        self.client.login(username="sales", password=PASSWORD)
        d = self.post_data(kind="project", **{"panels-TOTAL_FORMS": "3", "panels-2-name": "Mixer 3",
                                              "panels-0-DELETE": "on", "lines-2-panel": "2"})
        from django.http import QueryDict
        post = QueryDict(mutable=True)
        post.update({k: str(v) for k, v in d.items()})
        obj = autosave.save(self.users["sales"], Quotation.PROJECT, post)
        r = self.client.get(reverse("project_create") + f"?autosave={obj.pk}")
        blocks = r.context["blocks"]
        self.assertEqual([b["form"]["name"].value() for b in blocks], ["Mixer 2", "Mixer 3"])
        self.assertEqual([[f["description"].value() for f in b["mat_forms"]] for b in blocks], [[], ["Kabel"]])

    def test_convert_scales_to_printed_price_per_panel(self):
        from sales.project_views import _initial_from_quotation
        q = self.make()
        h, rows = _initial_from_quotation(q)
        self.assertEqual(D(h["material_value"]), q.material_price)
        self.assertNotIn("panel", rows[0])
        by_name = {r["name"]: r for r in rows}
        self.assertEqual(by_name["Sinamics G150"]["calc_price"], D("512500000"))
        self.assertEqual(by_name["Instalasi inverter"]["calc_price"], D("4100000"))
        self.assertEqual(by_name["Tarik kabel"]["calc_price"], D("7000000"))
        self.assertEqual(QuotationLine.objects.filter(quotation=q).count(), 4)
        # harga dicetak 0 → panel itu tidak mendapat bagian; hitungan 0 tetapi harga diisi → dibagi menurut qty
        q2 = self.make([(0, {"name": "A", "service_price": D("0")}), (3, {"name": "B", "material_price": D("9000000")})],
                       [line("Mat A", 0), line("Jasa A", 0, "service", "5000000"),
                        line("Mat B", 3, price="0", qty="3"), line("Jasa B", 3, "service", "8000000")])
        by_name = {r["name"]: r["calc_price"] for r in _initial_from_quotation(q2)[1]}
        self.assertEqual((by_name["Jasa A"], by_name["Mat B"], by_name["Jasa B"]), (D("0"), D("3000000"), D("8200000")))

    def test_old_autosave_keeps_typed_price_and_empty_panel_post(self):
        from .models import QuotationAutosave
        self.client.login(username="sales", password=PASSWORD)
        old = QuotationAutosave.objects.create(user=self.users["sales"], kind=Quotation.PROJECT, n_lines=1, data={
            "customer_name": "PT. LAMA", "material_price": "150000000", "lines-0-section": "material",
            "lines-0-description": "PLC", "lines-0-qty": "1", "lines-0-unit_price": "1000000"})
        r = self.client.get(reverse("project_create") + f"?autosave={old.pk}")
        self.assertContains(r, 'name="panels-0-material_price" value="150000000"')
        # kiriman tanpa form panel: pesan kesalahan, bukan error 500
        r = self.client.post(reverse("project_create"), self.post_data(**{"panels-TOTAL_FORMS": "0"}))
        self.assertContains(r, "Minimal satu panel harus diisi.")
