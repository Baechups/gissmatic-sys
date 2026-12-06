"""Transaksi Project (v1.10.19): BOQ material + jasa, nilai sesuai PO, termin dengan invoice per termin, BAST jasa —
terpisah dari daftar/piutang/laporan penjualan biasa."""
import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.models import Branch, CompanySetting
from core.tests_base import PASSWORD, Fixtures
from delivery import services as dsv
from inventory.models import Product, StockLevel

from . import project
from . import services as ss
from .models import Sale, SaleLine, SaleTerm

D = Decimal


class ProjectTxTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def header(self, **kw):
        h = {"customer": self.customer, "date": timezone.localdate(), "warehouse": self.gsby,
             "project_title": "1 Lot Upgrade PLC & HMI", "attn": "Bpk. Hendra", "customer_po": "PO-IPI/118",
             "material_value": D("160000000"), "service_value": D("46000000"), "tax_enabled": True, "tax_rate": D("11")}
        h.update(kw)
        return h

    def lines(self):
        return [
            {"section": "material", "code": "PLC-1", "name": "PLC Uji", "qty": D("2"), "unit": "PCS", "brand": "SIEMENS",
             "calc_price": D("50000000")},
            {"section": "material", "code": "SV660FS3R5I", "name": "Servo Drive SV660F 1.3 KW", "qty": D("2"),
             "unit": "PCS", "brand": "INOVANCE", "calc_price": D("14900000")},
            {"section": "service", "code": "", "name": "Programming PLC & HMI", "qty": D("1"), "unit": "lot",
             "calc_price": D("30000000")},
            {"section": "service", "code": "", "name": "Commissioning", "qty": D("5"), "unit": "DAY",
             "calc_price": D("3000000")},
        ]

    def terms(self, key="m90"):
        return [{"label": a, "basis": b, "percent": D(c), "condition": d, "due_days": e} for a, b, c, d, e in project.PRESETS[key][1]]

    def make(self, confirm=False, **kw):
        sale, _, warnings = project.save_project(self.users["sales"], self.header(**kw), self.lines(), self.terms())
        if confirm:
            ss.confirm_sale(sale.pk, self.users["sales"])
            sale.refresh_from_db()
        return sale

    # ------------------------------------------------------------ simpan & termin
    def test_values_follow_po_and_terms_sum_to_contract(self):
        s = self.make()
        self.assertEqual(s.kind, Sale.PROJECT)
        self.assertEqual(project.section_values(s), (D("160000000"), D("46000000")))
        self.assertEqual((s.taxable_amount, s.tax_amount, s.total), (D("206000000"), D("22660000"), D("228660000")))
        lines = list(s.lines.select_related("product"))
        self.assertEqual([l.section for l in lines], ["material", "material", "service", "service"])
        self.assertEqual([l.unit_price for l in lines][:2], [D("61633282"), D("18366718")])
        self.assertEqual(lines[2].unit_price + 5 * lines[3].unit_price, D("46000000"))   # sisa pembulatan ke baris qty 1
        self.assertEqual((lines[1].product.track_stock, lines[2].product.track_stock), (True, False))
        self.assertEqual((lines[2].product_sku, lines[3].unit), ("Programming PLC & HMI", "day"))
        self.assertEqual(lines[0].calc_price, D("50000000"))
        terms = list(s.terms.all())
        self.assertEqual([t.dpp for t in terms], [D("144000000"), D("8000000"), D("8000000"), D("46000000")])
        self.assertEqual(sum(t.total for t in terms), s.total)
        self.assertFalse(s.service_only)

    def test_term_validation(self):
        bad = self.terms()
        bad[0]["percent"] = D("80")
        with self.assertRaises(BusinessError):
            project.save_project(self.users["sales"], self.header(), self.lines(), bad)
        mixed = self.terms() + [{"label": "X", "basis": "total", "percent": D("100"), "condition": "", "due_days": 30}]
        with self.assertRaises(BusinessError):
            project.save_project(self.users["sales"], self.header(), self.lines(), mixed)
        with self.assertRaises(BusinessError):          # jasa belum punya termin
            project.save_project(self.users["sales"], self.header(), self.lines(), self.terms()[:3])
        s, _, _ = project.save_project(self.users["sales"], self.header(tax_enabled=False), self.lines(), self.terms("dp30"))
        self.assertEqual([t.dpp for t in s.terms.all()], [D("61800000"), D("144200000")])
        self.assertEqual(s.total, D("206000000"))

    # ------------------------------------------------------------ stok & surat jalan
    def test_confirm_reduces_material_stock_and_sj_excludes_service(self):
        s = self.make(confirm=True)
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, D("8"))
        rows = dsv.outstanding_lines(s)
        self.assertEqual([l.section for l, _, _ in rows], ["material", "material"])
        jasa = s.lines.get(product_sku="Programming PLC & HMI")
        with self.assertRaises(BusinessError):
            dsv.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()}, [{"sale_line": jasa, "qty": D("1")}])
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("delivery_list") + "?tab=pending"), s.number)
        self.assertContains(self.client.get(reverse("delivery_create", args=[s.pk])), "2 baris jasa project")
        with self.assertRaises(BusinessError):     # v1.10.34: material indent (stok 0) belum bisa dikirim
            dsv.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                [{"sale_line": l, "qty": l.qty} for l, _, _ in rows])
        self.assertFalse(StockLevel.objects.filter(qty__lt=0).exists())   # v1.10.40: indent tidak membuat stok minus
        from delivery.indent import sale_availability
        from inventory.services import stock_in
        avail = sale_availability(s)
        for l, _, rem in rows:                     # barang indent datang (barang masuk)
            if avail.get(l.pk, 0) < rem:
                stock_in(l.product, self.gsby, rem - avail.get(l.pk, 0), self.users["gudang"], reason="barang datang")
        dsv.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                            [{"sale_line": l, "qty": l.qty} for l, _, _ in rows])
        self.assertEqual(dsv.delivery_status(s), "done")
        self.assertNotContains(self.client.get(reverse("delivery_list") + "?tab=pending"), s.number)

    def test_regular_sale_still_ships_service_lines(self):
        # dikembalikan seperti semula (v1.10.18 dibatalkan): penjualan biasa tetap memuat baris non-stok di SJ
        jasa = Product.objects.create(sku="JASA-X", name="Jasa X", unit="lot", track_stock=False)
        s, _ = ss.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby},
                             [{"product": self.product, "qty": D("1"), "unit_price": D("100"), "discount_percent": 0},
                              {"product": jasa, "qty": D("1"), "unit_price": D("100"), "discount_percent": 0}])
        ss.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(len(dsv.outstanding_lines(s)), 2)

    # ------------------------------------------------------------ invoice termin & pembayaran
    def test_term_invoices_numbering_payment_and_cancel(self):
        s = self.make(confirm=True)
        t1, t2, t3, t4 = s.terms.all()
        today = timezone.localdate()
        inv1, created = project.invoice_term(t1.pk, self.users["admin"], today)
        self.assertTrue(created and inv1.number.startswith("INV-"))
        self.assertEqual(inv1.due_date, today + dt.timedelta(days=30))
        with self.assertRaises(BusinessError):           # nomor ganda
            project.invoice_term(t2.pk, self.users["admin"], today, number=inv1.number)
        # invoice penjualan biasa tetap urut INV yang sama, tidak bentrok
        from invoicing.services import create_invoice
        reg, _ = ss.save_draft(self.users["sales"], {"date": today, "customer": self.customer, "warehouse": self.gsby},
                               [{"product": self.product2, "qty": D("1"), "unit_price": D("1000"), "discount_percent": 0}])
        ss.confirm_sale(reg.pk, self.users["sales"])
        inv, _ = create_invoice(reg.pk, self.users["admin"], today)
        self.assertNotEqual(inv.number, inv1.number)
        project.invoice_term(t2.pk, self.users["admin"], s.date - dt.timedelta(days=0) if s.date < today else today)
        SaleTerm.objects.filter(pk=t2.pk).update(due_date=today - dt.timedelta(days=1))
        ss.add_payment(s.pk, self.users["admin"], today, D("159840000"), "transfer")
        s.refresh_from_db()
        st = {r["term"].pk: r["status"] for r in project.term_rows(s)}
        self.assertEqual((st[t1.pk], st[t2.pk], st[t3.pk], st[t4.pk]), ("lunas", "telat", "belum", "bast"))
        with self.assertRaises(BusinessError):           # termin 1 sudah dibayar
            project.cancel_term_invoice(t1.pk, self.users["admin"], "salah nominal")
        project.cancel_term_invoice(t2.pk, self.users["admin"], "salah tanggal")
        self.assertEqual(SaleTerm.objects.get(pk=t2.pk).number, "")
        with self.assertRaises(BusinessError):           # batal transaksi ditolak selama ada invoice termin
            ss.cancel_sale(s.pk, self.users["admin"], "PO dibatalkan pelanggan")
        sm = project.summary(s)
        self.assertEqual((sm["invoiced"], sm["unpaid_invoiced"], sm["outstanding"]), (D("159840000"), D("0"), D("68820000")))

    def test_term_invoice_may_be_backdated_to_po_date(self):
        """v1.10.94: invoice termin boleh bertanggal mundur sampai Tgl PO (transaksi lama yang telat diinput)."""
        s = self.make(confirm=True)
        t1 = s.terms.order_by("position").first()
        old = s.date - dt.timedelta(days=40)
        with self.assertRaisesMessage(BusinessError, "sebelum tanggal penjualan"):
            project.invoice_term(t1.pk, self.users["admin"], old)
        self.client.login(username="admin", password=PASSWORD)
        self.assertContains(self.client.get(reverse("ptx_detail", args=[s.pk])), "ubah PO")
        r = self.client.post(reverse("sale_po_info", args=[s.pk]), {"customer_po": "PO-LAMA", "customer_po_date": old.isoformat()}, follow=True)
        self.assertContains(r, "PO-LAMA")
        with self.assertRaisesMessage(BusinessError, "sebelum Tgl PO"):
            project.invoice_term(t1.pk, self.users["admin"], old - dt.timedelta(days=1))
        self.assertContains(self.client.get(reverse("ptx_term_invoice", args=[t1.pk])), f'min="{old.isoformat()}"')
        inv, created = project.invoice_term(t1.pk, self.users["admin"], old)
        self.assertTrue(created)
        self.assertEqual(inv.invoice_date, old)
        with self.assertRaisesMessage(BusinessError, "sebelum Tgl PO"):
            project.update_term_invoice(inv.pk, self.users["admin"], inv.number, old - dt.timedelta(days=2), inv.due_days)

    def test_bast_unlocks_service_term(self):
        s = self.make(confirm=True)
        t4 = s.terms.get(basis="service")
        self.assertEqual(next(r["status"] for r in project.term_rows(s) if r["term"].pk == t4.pk), "bast")
        project.set_bast(s.pk, self.users["gudang"], "BAST/001/X/26", timezone.localdate())
        s.refresh_from_db()
        self.assertEqual(next(r["status"] for r in project.term_rows(s) if r["term"].pk == t4.pk), "belum")

    def test_bast_signer_form_and_new_format(self):
        """v1.10.51: BAST format baru (judul berspasi, 2 paragraf) + penanda tangan "Diserahkan Oleh" diisi di form."""
        from django.template.loader import render_to_string
        s = self.make(confirm=True)
        self.assertEqual(project.bast_signer(s), ("Sales", ""))                           # belum diisi → sales project
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("ptx_detail", args=[s.pk]))
        self.assertContains(r, 'name="ba_signer_name"')
        self.client.post(reverse("ptx_bast", args=[s.pk]), {"ba_number": "051/BA/X/26", "ba_date": "2026-10-16",
                                                            "ba_signer_name": " Budi  Santoso ", "ba_signer_title": "Engineering"})
        s.refresh_from_db()
        self.assertEqual((s.ba_number, s.ba_signer_name, s.ba_signer_title), ("051/BA/X/26", "Budi Santoso", "Engineering"))
        self.assertEqual(project.bast_signer(s), ("Budi Santoso", "Engineering"))
        s2 = self.make(confirm=True)
        self.assertEqual(project.bast_signer(s2), ("Sales", ""))                          # tidak ikut project lain
        co = CompanySetting.get()
        self.assertEqual(project.bast_city(s2, co), co.quotation_city)                    # kota perusahaan, apa pun cabangnya
        s2.branch = Branch.objects.get(code="JKT")
        self.assertEqual((project.bast_city(s2, co), project.bast_signer(s2)), (co.quotation_city, ("Sales", "")))
        s2.branch = None
        self.assertEqual(project.bast_city(s2, co), co.quotation_city)
        html = render_to_string("sales/ptx_berita_acara.html", {
            "sale": s, "co": co, "ba_number": s.ba_number, "ba_city": "Surabaya",
            "signer_name": "Winarko Sungono", "signer_title": "Engineering"})
        self.assertIn("Surabaya, ....", html)                                             # tanggal dikosongkan
        self.assertNotIn("2026", html.split('class="ba-city"')[1][:60])
        self.assertIn("No. : 051/BA/X/26", html)
        self.assertIn('Telah diselesaikan Pekerjaan <b>"1 Lot Upgrade PLC &amp; HMI"</b>', html)
        self.assertIn("No PO : PO-IPI/118.", html)
        self.assertIn("(Winarko Sungono)", html)
        self.assertIn(s.customer_name.upper(), html)
        self.assertNotIn('class="items"', html)                                          # tanpa tabel rincian

    def test_bast_word_download(self):
        """v1.10.55: BAST jasa bisa diunduh sebagai Word (.docx) — isi sama dengan PDF, diedit sendiri."""
        from io import BytesIO

        from docx import Document
        s = self.make(confirm=True)
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("ptx_detail", args=[s.pk])), "BAST jasa (Word)")
        r = self.client.get(reverse("ptx_bast_docx", args=[s.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn(".docx", r["Content-Disposition"])
        doc = Document(BytesIO(r.content))
        text = "\n".join(p.text for p in doc.paragraphs)
        cells = "\n".join(c.text for row in doc.tables[0].rows for c in row.cells)
        self.assertIn("B E R I T A   A C A R A", text)
        self.assertIn(f"No. : {s.number}", text)                                          # No. BAST kosong → no. transaksi
        self.assertIn('Pekerjaan "1 Lot Upgrade PLC & HMI"', text)
        self.assertIn("No PO : PO-IPI/118.", text)
        self.assertIn(f"{CompanySetting.get().quotation_city}, ....", text)
        self.assertIn("(Sales)", cells)
        self.assertIn(s.customer_name.upper(), cells)
        self.client.login(username="admin", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("ptx_bast_docx", args=[s.pk])).status_code, 200)

    # ------------------------------------------------------------ terpisah dari penjualan biasa
    def test_separate_from_sales_lists_reports_and_dashboard(self):
        s = self.make(confirm=True)
        t1 = s.terms.first()
        project.invoice_term(t1.pk, self.users["admin"], timezone.localdate())
        ss.add_payment(s.pk, self.users["admin"], timezone.localdate(), D("1000000"), "transfer")
        self.client.login(username="owner", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("sale_list")), s.number)
        self.assertNotContains(self.client.get(reverse("receivable_list")), s.number)
        self.assertNotContains(self.client.get(reverse("payment_list")), s.number)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        from sales.reports import build_report
        today = timezone.localdate()
        self.assertEqual(build_report(today.replace(day=1), today)["count"], 0)
        self.assertContains(self.client.get(reverse("ptx_list")), s.number)
        self.assertRedirects(self.client.get(reverse("sale_detail", args=[s.pk])), reverse("ptx_detail", args=[s.pk]))
        self.assertEqual(Sale.objects.items().count(), 0)

    # ------------------------------------------------------------ halaman
    def test_material_supply_ready_indent_from_form(self):
        """v1.10.50: baris material project bisa dipilih Otomatis / Ready stock / Indent seperti Transaksi Penjualan."""
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("ptx_create")), "js/ptx.")       # nama static ber-hash di produksi
        before = StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty
        post = {"customer": self.customer.pk, "project_title": "Panel VSD", "date": timezone.localdate().isoformat(),
                "warehouse": self.gsby.pk, "material_value": "", "service_value": "", "tax_enabled": "", "token": "",
                "m_code": ["PLC-1", "SV660FS3R5I"], "m_name": ["PLC Uji", "Servo"], "m_qty": ["2", "1"],
                "m_unit": ["PCS", "PCS"], "m_brand": ["", ""], "m_price": ["4000000", "1000000"],
                "m_supply": ["indent", ""],
                "t_label": ["Material 100%"], "t_basis": ["material"], "t_pct": ["100"], "t_cond": [""], "t_days": ["30"]}
        r = self.client.post(reverse("ptx_create"), post)
        s = Sale.objects.projects().get()
        self.assertRedirects(r, reverse("ptx_detail", args=[s.pk]))
        self.assertEqual(s.lines.get(product_sku="PLC-1").supply, SaleLine.INDENT)       # dipilih indent walau stok ada
        self.assertEqual(s.lines.get(product_sku="SV660FS3R5I").supply, SaleLine.INDENT)  # otomatis: barang baru stok 0
        r = self.client.get(reverse("ptx_form", args=[s.pk]))
        self.assertContains(r, '"supply": "indent"')                                   # pilihan tampil lagi saat diubah
        ss.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, before)  # indent: tidak dipotong
        post.update(token="", m_supply=["ready", ""], project_title="Panel VSD 2")
        self.client.post(reverse("ptx_create"), post)
        s2 = Sale.objects.projects().get(project_title="Panel VSD 2")
        self.assertEqual(s2.lines.get(product_sku="PLC-1").supply, SaleLine.READY)

    def test_form_detail_and_term_invoice_pages(self):
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("ptx_create")).status_code, 200)
        post = {"customer": self.customer.pk, "project_title": "Panel VSD", "date": timezone.localdate().isoformat(),
                "warehouse": self.gsby.pk, "material_value": "10000000", "service_value": "", "tax_enabled": "on",
                "tax_rate": "11", "token": "",
                "m_code": ["PLC-1", ""], "m_name": ["PLC Uji", ""], "m_qty": ["2", "1"], "m_unit": ["PCS", ""],
                "m_brand": ["SIEMENS", ""], "m_price": ["4000000", ""],
                "s_name": ["Instalasi panel"], "s_qty": ["1"], "s_unit": ["LOT"], "s_price": ["2500000"],
                "t_label": ["DP 30%", "70%"], "t_basis": ["total", "total"], "t_pct": ["30", "70"],
                "t_cond": ["Setelah PO", "Setelah selesai"], "t_days": ["14", "45"], "action": "confirm"}
        r = self.client.post(reverse("ptx_create"), post)
        s = Sale.objects.projects().get()
        self.assertRedirects(r, reverse("ptx_detail", args=[s.pk]))
        self.assertEqual((s.status, s.taxable_amount, s.total), (Sale.CONFIRMED, D("12500000"), D("13875000")))
        self.assertEqual(s.lines.get(section=SaleLine.SERVICE).product_sku, "Instalasi panel")
        r = self.client.get(reverse("ptx_detail", args=[s.pk]))
        self.assertContains(r, "Termin pembayaran")
        self.assertContains(r, "Buat invoice")
        t = s.terms.first()
        r = self.client.post(reverse("ptx_term_invoice", args=[t.pk]), {"invoice_date": timezone.localdate().isoformat(),
                                                                       "due_days": "14", "notes": "DP"})
        t.refresh_from_db()
        self.assertRedirects(r, reverse("ptx_term_doc", args=[t.pk]))
        r = self.client.get(reverse("ptx_term_doc", args=[t.pk]))
        self.assertContains(r, t.number)
        self.assertContains(r, "Termin 1 dari 2")
        self.assertEqual(self.client.get(reverse("ptx_term_xlsx", args=[t.pk])).status_code, 200)
        r = self.client.get(reverse("payment_add", args=[s.pk]))
        self.assertContains(r, 'value="' + str(int(t.total)))      # nominal usul = invoice termin belum dibayar

    def test_quotation_project_becomes_transaction(self):
        from quotations import project as qproject
        from quotations import services as qsv
        from quotations.models import Quotation
        h = {"date": timezone.localdate(), "customer": self.customer, "customer_name": "PT Pelanggan", "attn": "Bpk. A",
             "cc": "", "phone": "", "email": "", "location": "", "subject": "Penawaran", "intro": qproject.DEFAULT_INTRO,
             "closing": qproject.DEFAULT_CLOSING, "city": "Surabaya", "signer_name": "X", "signer_title": "",
             "project_title": "Lift Blank Feeder", "scope": "", "notes": "", "sf_percent": D("2.5"), "round_to": 100000,
             "eur_rate": D("18000"), "price_level": "1", "price_minus": "0", "price_up": "0", "material_price": None,
             "service_price": None, "print_line_prices": False, **qproject.DEFAULT_TERMS}
        ql = [{"product": None, "type_code": "PLC-1", "description": "PLC Uji", "qty": D("1"), "uom": "PC", "brand": "",
               "section": "material", "stock_note": "", "list_price": D("1000000"), "list_currency": "IDR",
               "price_level": "0", "price_factor": D("1")},
              {"product": None, "type_code": "", "description": "Commissioning", "qty": D("2"), "uom": "DAY", "brand": "",
               "section": "service", "stock_note": "", "list_price": D("500000"), "list_currency": "IDR",
               "price_level": "0", "price_factor": D("1")}]
        hq, lq = qproject.prepare(h, ql)
        q, _ = qsv.save_quotation(self.users["sales"], hq, lq, sales_code="P")
        with self.assertRaises(BusinessError):
            qsv.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("project_detail", args=[q.pk])), "Jadikan transaksi project")
        r = self.client.get(reverse("ptx_create") + f"?qtt={q.pk}")
        self.assertContains(r, q.number)
        self.assertContains(r, "Commissioning")
        hdr = {"customer": self.customer.pk, "project_title": "Lift Blank Feeder", "quotation": q.pk,
               "date": timezone.localdate().isoformat(), "warehouse": self.gsby.pk,
               "material_value": str(int(q.material_price)), "service_value": str(int(q.service_price)),
               "m_code": ["PLC-1"], "m_name": ["PLC Uji"], "m_qty": ["1"], "m_unit": ["PC"], "m_brand": [""], "m_price": ["1000000"],
               "s_name": ["Commissioning"], "s_qty": ["2"], "s_unit": ["DAY"], "s_price": ["500000"],
               "t_label": ["100%"], "t_basis": ["total"], "t_pct": ["100"], "t_cond": [""], "t_days": ["30"]}
        self.client.post(reverse("ptx_create"), hdr)
        s = Sale.objects.projects().get()
        q.refresh_from_db()
        self.assertEqual((q.sale_id, q.status), (s.pk, Quotation.ACCEPTED))
        self.assertEqual(s.subtotal, q.project_total)
        self.assertRedirects(self.client.get(reverse("project_form", args=[q.pk])), reverse("project_detail", args=[q.pk]))

    def test_coretax_includes_term_invoices(self):
        self.customer.npwp = "0123456789012345"
        self.customer.save()
        s = self.make(confirm=True)
        t1 = s.terms.first()
        project.invoice_term(t1.pk, self.users["admin"], timezone.localdate())
        t1.refresh_from_db()
        self.client.login(username="admin", password=PASSWORD)
        month = timezone.localdate().strftime("%Y-%m")
        self.assertContains(self.client.get(reverse("invoice_coretax") + f"?month={month}"), t1.number)
        xml = self.client.get(reverse("invoice_coretax") + f"?month={month}&download=1").content.decode()
        self.assertIn(t1.number, xml)
        self.assertIn("<TaxBase>144000000</TaxBase>", xml)
