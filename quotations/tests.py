import datetime as dt
import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from core.exceptions import BusinessError
from core.models import CompanySetting
from core.tests_base import PASSWORD, Fixtures
from inventory.models import StockLevel
from sales.models import Sale

from . import services
from .models import Quotation


class QuotationTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.users["sales"].sales_code = "C"
        cls.users["sales"].save()

    def header(self, **kw):
        h = {"date": dt.date(2026, 10, 22), "customer": self.customer, "customer_name": "PT. Sinar Kertas Contoh 2",
             "attn": "Ibu Titik", "phone": "0291-555104", "email": "a@b.com", "location": "PATI", "lamp": "-",
             "subject": "Quotation", "brand": "SIEMENS", "intro": "Penawaran {brand}", "price_term": "netto",
             "payment_term": "30 hari", "payment_note": "", "delivery_term": "Ready", "extra_terms": "", "validity": "3 hari",
             "closing": "", "show_grand_total": True, "city": "Surabaya", "signer_name": "Putri",
             "signer_title": "Automation Division."}
        h.update(kw)
        return h

    def line(self, **kw):
        l = {"product": self.product, "type_code": "PLC-1", "description": "PLC", "qty": Decimal("1"), "uom": "PC",
             "unit_price": Decimal("43054000"), "stock_note": "READY SBY"}
        l.update(kw)
        return l

    def test_numbering_format_and_sequence(self):
        co = CompanySetting.get(); co.quotation_next_number = 1577; co.save()
        q1, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], sales_code="C")
        q2, _ = services.save_quotation(self.users["sales"], self.header(date=dt.date(2026, 11, 2)), [self.line()], sales_code="c")
        self.assertEqual(q1.number, "1577/QTT/X/26/C")
        self.assertEqual(q2.number, "1578/QTT/XI/26/C")
        self.assertEqual(q1.subtotal, Decimal("43054000"))

    def test_idempotent_create(self):
        k = uuid.uuid4()
        a, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], idempotency_key=k)
        b, created = services.save_quotation(self.users["sales"], self.header(), [self.line()], idempotency_key=k)
        self.assertEqual(a.pk, b.pk); self.assertFalse(created)
        self.assertEqual(Quotation.objects.count(), 1)

    def test_pdf_and_page_and_no_stock_change(self):
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line(), self.line(product=None, type_code="CUSTOM-X", qty=2, unit_price=500)])
        before = StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, "43,054,000")
        self.assertContains(r, "Ibu Titik")
        self.assertContains(r, "m-top")                  # kepala dokumen: logo · lencana · QUOTATION
        r = self.client.get(reverse("quotation_pdf", args=[q.pk]))
        self.assertEqual(r.content[:4], b"%PDF")
        self.assertIn("PT. Sinar Kertas Contoh 2", r["Content-Disposition"])
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, before)
        self.assertEqual(Sale.objects.count(), 0)

    def test_convert_to_sale_once_and_skip_non_catalog(self):
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line(qty=2), self.line(product=None, type_code="CUSTOM-X")])
        sale, skipped, created = services.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertTrue(created); self.assertEqual(skipped, [])      # v1.9.71: barang bebas → barang non-stok
        self.assertEqual(sale.status, Sale.DRAFT)
        self.assertEqual(sale.lines.get(product__sku="PLC-1").unit_price, Decimal("43054000"))
        self.assertTrue(sale.lines.get(product__sku="CUSTOM-X").product.track_stock)     # v1.10.12: barang luar katalog = barang stok
        sale2, _, created2 = services.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertFalse(created2); self.assertEqual(sale2.pk, sale.pk)
        q.refresh_from_db(); self.assertEqual(q.status, Quotation.ACCEPTED)
        from core.exceptions import BusinessError
        with self.assertRaises(BusinessError):
            services.save_quotation(self.users["sales"], self.header(), [self.line()], quotation=q)
        r = services.revise(q.pk, self.users["sales"])
        self.assertNotEqual(r.number, q.number); self.assertIsNone(r.sale_id)

    def test_http_create_and_permissions(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("quotation_list")).status_code, 200)    # v1.9.87: Gudang lihat saja
        self.assertEqual(self.client.get(reverse("quotation_create")).status_code, 403)
        self.client.logout(); self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_create"))
        self.assertContains(r, "/QTT/")              # nomor otomatis terisi di form
        data = {"token": str(uuid.uuid4()), "date": "2026-10-22", "customer": self.customer.pk, "customer_name": "",
                "attn": "Ibu Titik", "phone": "", "email": "", "location": "PATI", "lamp": "-", "subject": "Quotation",
                "brand": "SIEMENS", "intro": "Penawaran {brand}", "price_term": "netto", "payment_term": "", "payment_note": "",
                "delivery_term": "", "extra_terms": "", "validity": "", "closing": "", "city": "Surabaya",
                "signer_name": "Putri", "signer_title": "", "sales_code": "C",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": "", "lines-0-type_code": "plc-1", "lines-0-description": "", "lines-0-qty": "1",
                "lines-0-uom": "PC", "lines-0-unit_price": "1000", "lines-0-stock_note": ""}
        r = self.client.post(reverse("quotation_create"), data)
        self.assertEqual(r.status_code, 302)
        q = Quotation.objects.get()
        self.assertEqual(q.customer_name, self.customer.name)
        self.assertEqual(q.lines.get().product, self.product)  # Type cocok SKU → terhubung otomatis
        self.assertTrue(q.number.endswith("/C"))


class ManualNumberAndMakerTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.users["sales"].full_name = "Maria"
        cls.users["sales"].sales_code = "M"
        cls.users["sales"].save()

    def header(self, **kw):
        h = {"date": dt.date(2026, 10, 22), "customer": self.customer, "customer_name": "PT X", "subject": "Quotation",
             "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "Maria"}
        h.update(kw)
        return h

    def line(self):
        return [{"product": None, "type_code": "X1", "qty": 1, "unit_price": 100}]

    def test_manual_number_unique_and_auto_continues(self):
        from core.exceptions import BusinessError
        q1, _ = services.save_quotation(self.users["sales"], self.header(), self.line(), number=" 2001/QTT/X/26/M ")
        self.assertEqual((q1.number, q1.seq), ("2001/QTT/X/26/M", 2001))
        with self.assertRaises(BusinessError):     # angka urut sama
            services.save_quotation(self.users["sales"], self.header(), self.line(), number="2001/QTT/X/26/C")
        with self.assertRaises(BusinessError):     # tanpa angka urut
            services.save_quotation(self.users["sales"], self.header(), self.line(), number="QTT/X/26")
        q2, _ = services.save_quotation(self.users["sales"], self.header(), self.line(), sales_code="M")
        self.assertEqual(q2.number, "2002/QTT/X/26/M")
        q2b, _ = services.save_quotation(self.users["admin"], self.header(), self.line(), quotation=q2, number="2050/QTT/X/26/M")
        self.assertEqual((q2b.number, q2b.seq), ("2050/QTT/X/26/M", 2050))

    def test_http_number_field_and_maker_shown(self):
        import uuid as _uuid
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_create"))
        auto = r.context["header"].initial["number"]
        data = {"token": str(_uuid.uuid4()), "number": "1999/QTT/X/26/M", "number_auto": auto,
                "date": "2026-10-22", "customer": self.customer.pk, "customer_name": "", "subject": "Quotation",
                "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "Maria", "lamp": "-",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-type_code": "PLC-1", "lines-0-qty": "1", "lines-0-uom": "PC", "lines-0-unit_price": "100"}
        r = self.client.post(reverse("quotation_create"), data)
        self.assertEqual(r.status_code, 302)
        q = Quotation.objects.get()
        self.assertEqual(q.number, "1999/QTT/X/26/M")
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("quotation_list"), {"maker": self.users["sales"].pk})
        self.assertContains(r, "Maria")
        self.assertContains(r, "1999/QTT/X/26/M")
        # dijadikan penjualan oleh admin → Sales tetap Maria
        sale, _, _ = services.convert_to_sale(q.pk, self.users["admin"], self.gsby)
        self.assertEqual(sale.salesperson, self.users["sales"])
        r = self.client.get(reverse("sale_list"), {"sales": self.users["sales"].pk})
        self.assertContains(r, sale.number)
        self.assertContains(self.client.get(reverse("sale_detail", args=[sale.pk])), "Maria")


class ShippingOptionalTests(TestCase):
    def test_shipping_cost_blank_or_decimal_is_valid(self):
        from quotations.forms import QuotationHeaderForm as F
        for v in ["", "0.00", "150000", "150000.00"]:
            f = F(data={"shipping_cost": v})
            f.is_valid()
            self.assertNotIn("shipping_cost", f.errors, v)


class BranchTests(QuotationTests):
    def test_branch_from_user_flows_to_sale_and_filters(self):
        from core.models import Branch
        jkt = Branch.objects.get(code="JKT")
        u = self.users["sales"]
        u.branch = jkt
        u.save()
        q, _ = services.save_quotation(u, self.header(), [self.line()], sales_code="C")
        self.assertEqual(q.branch, jkt)
        sale = services.convert_to_sale(q.pk, self.users["admin"], self.gsby)[0]
        self.assertEqual(sale.branch, jkt)
        self.client.login(username="owner", password=PASSWORD)
        self.assertContains(self.client.get(reverse("quotation_list"), {"branch": jkt.pk}), q.number)
        self.assertNotContains(self.client.get(reverse("quotation_list"), {"branch": self.sby.pk}), q.number)
        self.assertContains(self.client.get(reverse("sale_list"), {"branch": jkt.pk}), sale.number)
        self.assertNotContains(self.client.get(reverse("sale_list"), {"branch": self.sby.pk}), sale.number)
        self.assertEqual(self.client.get(reverse("invoice_list"), {"branch": jkt.pk}).status_code, 200)
        self.assertEqual(self.client.get(reverse("payment_list"), {"branch": jkt.pk}).status_code, 200)
        self.assertEqual(self.client.get(reverse("sales_report"), {"branch": jkt.pk}).status_code, 200)

    def test_setting_user_branch_backfills_old_documents(self):
        from core.models import Branch
        u = self.users["sales"]
        u.branch = None   # user lama yang belum punya cabang
        u.save()
        q, _ = services.save_quotation(u, self.header(), [self.line()], sales_code="C")
        self.assertIsNone(q.branch)
        jkt = Branch.objects.get(code="JKT")
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.post(reverse("user_edit", args=[u.pk]), {
            "username": u.username, "full_name": "Maria", "roles": ["sales"], "is_active": "on", "branch": jkt.pk})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        q.refresh_from_db()
        self.assertEqual(q.branch, jkt)


class BulkDeleteTests(QuotationTests):
    def test_bulk_delete_rules(self):
        own, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], sales_code="C")
        other, _ = services.save_quotation(self.users["admin"], self.header(), [self.line()], sales_code="A")
        conv, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], sales_code="C")
        services.convert_to_sale(conv.pk, self.users["admin"], self.gsby)
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("quotation_list")), "js-bulk-item")
        r = self.client.post(reverse("quotation_bulk_delete"), {"ids": [own.pk, other.pk, conv.pk], "next": "/penawaran/"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Quotation.objects.filter(pk=own.pk).exists())
        self.assertTrue(Quotation.objects.filter(pk=other.pk).exists())   # milik orang lain
        self.assertTrue(Quotation.objects.filter(pk=conv.pk).exists())    # sudah jadi penjualan
        self.client.login(username="admin", password=PASSWORD)
        self.client.post(reverse("quotation_bulk_delete"), {"ids": [other.pk]})
        self.assertFalse(Quotation.objects.filter(pk=other.pk).exists())
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.post(reverse("quotation_bulk_delete"), {"ids": [conv.pk]}).status_code, 403)


class DeleteCancelledTests(QuotationTests):
    def test_quotation_of_cancelled_sale_deletable_by_admin_only(self):
        from sales import services as ss
        from sales.models import Sale
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], sales_code="C")
        sale = services.convert_to_sale(q.pk, self.users["admin"], self.gsby)[0]
        if sale.status == Sale.DRAFT:
            ss.confirm_sale(sale.pk, self.users["admin"]) if hasattr(ss, "confirm_sale") else None
        sale.refresh_from_db()
        Sale.objects.filter(pk=sale.pk).update(status=Sale.CANCELLED)
        n, skipped = services.delete_quotations([q.pk], self.users["sales"])
        self.assertEqual(n, 0)
        n, skipped = services.delete_quotations([q.pk], self.users["admin"])
        self.assertEqual(n, 1)
        self.assertTrue(Sale.objects.filter(pk=sale.pk).exists())


class DocumentShippingTests(TestCase):
    """Ongkos kirim tidak tampil di dokumen penawaran; dibagi ke harga barang."""

    def _q(self, lines, ship):
        from types import SimpleNamespace as NS
        ls = [NS(type_code=f"T{i}", description="", qty=Decimal(q), uom="PC", stock_note="",
                 unit_price=Decimal(p), line_total=Decimal(q) * Decimal(p), pk=i, parent_id=None)
              for i, (q, p) in enumerate(lines)]
        return NS(lines=NS(all=lambda: ls), shipping_cost=Decimal(ship))

    def test_single_line_absorbs_shipping(self):
        from .docprice import document_lines
        lines, total = document_lines(self._q([("1", "14438000")], "2000"))
        self.assertEqual(lines[0].unit_price, Decimal("14440000"))
        self.assertEqual(total, Decimal("14440000"))

    def test_multi_line_total_exact(self):
        from .docprice import document_lines
        lines, total = document_lines(self._q([("2", "29519000"), ("1", "11892000")], "150000"))
        self.assertEqual(total, Decimal("71080000"))
        self.assertEqual(sum(l.line_total for l in lines), total)
        for l in lines:
            self.assertEqual(l.line_total, l.qty * l.unit_price)
            self.assertEqual(l.unit_price, l.unit_price.quantize(Decimal("0.01")))

    def test_no_qty_one_line_overage_is_tiny(self):
        from .docprice import document_lines
        _, total = document_lines(self._q([("2", "1000"), ("4", "500")], "1001"))
        self.assertGreaterEqual(total, Decimal("5001"))
        self.assertLessEqual(total - Decimal("5001"), Decimal("1"))

    def test_zero_shipping_unchanged(self):
        from .docprice import document_lines
        lines, total = document_lines(self._q([("3", "1000")], "0"))
        self.assertEqual((lines[0].unit_price, total), (Decimal("1000"), Decimal("3000")))


class ShippingNotPrintedTests(QuotationTests):
    """Ongkir: per pc di baris (internal, sudah masuk @Price); tidak pernah tampil sebagai baris di dokumen."""

    def _doc_html(self, q):
        from django.template.loader import render_to_string

        from .views import _doc_context
        return render_to_string("quotations/document.html", _doc_context(q, for_pdf=False))

    def test_per_unit_shipping_stored_and_not_printed(self):
        q, _ = services.save_quotation(self.users["sales"], self.header(),
                                       [self.line(qty=Decimal("3"), unit_price=Decimal("14440000"),
                                                  ship_per_unit=Decimal("2000"))])
        l = q.lines.get()
        self.assertEqual(l.ship_per_unit, Decimal("2000"))
        self.assertEqual(l.line_total, Decimal("43320000"))       # 3 × (harga termasuk ongkir/pc)
        html = self._doc_html(q)
        self.assertNotIn("ONGKOS KIRIM", html)
        self.assertIn("14,440,000", html)
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, "Internal (tidak dicetak)")      # catatan internal di layar
        # revisi ikut membawa ongkir per pc
        q2 = services.revise(q.pk, self.users["sales"])
        q2 = q2[0] if isinstance(q2, tuple) else q2
        self.assertEqual(q2.lines.get().ship_per_unit, Decimal("2000"))

    def test_legacy_header_shipping_folded_into_price(self):
        q, _ = services.save_quotation(self.users["sales"], self.header(shipping_cost=Decimal("2000")),
                                       [self.line(unit_price=Decimal("14438000"))])
        html = self._doc_html(q)
        self.assertNotIn("ONGKOS KIRIM", html)
        self.assertIn("14,440,000", html)                         # 14.438.000 + 2.000 dimasukkan ke harga

    def test_docprice_multi_line_exact(self):
        from types import SimpleNamespace as NS

        from .docprice import document_lines
        ls = [NS(type_code="A", description="", qty=Decimal(2), uom="PC", stock_note="", unit_price=Decimal(29519000),
                 line_total=Decimal(59038000), pk=1, parent_id=None),
              NS(type_code="B", description="", qty=Decimal(1), uom="PC", stock_note="", unit_price=Decimal(11892000),
                 line_total=Decimal(11892000), pk=2, parent_id=None)]
        lines, total = document_lines(NS(lines=NS(all=lambda: ls), shipping_cost=Decimal(150000)))
        self.assertEqual(total, Decimal(71080000))
        for x in lines:
            self.assertEqual(x.line_total, x.qty * x.unit_price)


class RevisionNumberTests(QuotationTests):
    def _orig(self):
        co = CompanySetting.get(); co.quotation_next_number = 1598; co.save()
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], number="1598/QTT/X/26/LK1/C")
        return q

    def test_revise_adds_r_suffix_and_keeps_original(self):
        q = self._orig()
        r1 = services.revise(q.pk, self.users["sales"])
        self.assertEqual(r1.number, "1598R1/QTT/X/26/LK1/C")
        self.assertEqual((r1.seq, r1.rev), (1598, 1))
        q.refresh_from_db()
        self.assertEqual(q.number, "1598/QTT/X/26/LK1/C")         # penawaran asal tetap ada & tidak berubah
        self.assertEqual(q.lines.count(), 1)
        r2 = services.revise(q.pk, self.users["sales"])
        self.assertEqual(r2.number, "1598R2/QTT/X/26/LK1/C")
        r3 = services.revise(r1.pk, self.users["sales"])          # revisi dari R1 saat R2 sudah ada
        self.assertEqual(r3.number, "1598R3/QTT/X/26/LK1/C")
        self.assertEqual(Quotation.objects.filter(seq=1598).count(), 4)
        # angka urut otomatis tidak terlompati oleh revisi
        nxt, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], sales_code="C")
        self.assertTrue(nxt.number.startswith("1599/"))

    def test_manual_revision_number_accepted_but_duplicates_rejected(self):
        from core.exceptions import BusinessError
        self._orig()
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], number="1598R1/QTT/X/26/LK1/C")
        self.assertEqual((q.seq, q.rev), (1598, 1))
        with self.assertRaises(BusinessError):
            services.save_quotation(self.users["sales"], self.header(), [self.line()], number="1598r1/QTT/X/26/C")
        with self.assertRaises(BusinessError):
            services.save_quotation(self.users["sales"], self.header(), [self.line()], number="1598/QTT/XI/26/C")

    def test_detail_button_shows_next_revision(self):
        q = self._orig()
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("quotation_detail", args=[q.pk])), "Revisi (R1)")
        r = self.client.post(reverse("quotation_revise", args=[q.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Quotation.objects.filter(number="1598R1/QTT/X/26/LK1/C").exists())


class CustomerTermsMemoryTests(QuotationTests):
    def test_terms_remembered_per_customer(self):
        from sales.models import Customer

        from .views import STANDARD_TERMS, _customer_info
        other = Customer.objects.create(name="PT Baru", phone="1", address="x", payment_terms_days=45)
        services.save_quotation(self.users["sales"], self.header(location="MOJOKERTO",
                                price_term="harga netto, Franco MOJOKERTO", payment_term="Max. 30 Hari setelah invoice.",
                                payment_note="TT 50% DP", validity="7 hari."), [self.line()])
        info = _customer_info()
        t = info[str(self.customer.pk)]["terms"]
        self.assertEqual((t["location"], t["payment_note"], t["validity"]), ("MOJOKERTO", "TT 50% DP", "7 hari."))
        self.assertTrue(info[str(self.customer.pk)]["known"])
        self.assertEqual(info[str(other.pk)]["terms"], STANDARD_TERMS)   # PT baru → syarat standar
        self.assertEqual(info[str(other.pk)]["days"], 45)                 # termin dari data pelanggan
        self.assertEqual(info[str(self.customer.pk)]["days"], CompanySetting.get().payment_terms_days)


class ClosingPerUserTests(QuotationTests):
    def test_closing_follows_last_saved_quotation_of_user(self):
        from .views import _defaults
        u = self.users["sales"]
        q1, _ = services.save_quotation(u, self.header(closing="Penutup A"), [self.line()])
        services.save_quotation(u, self.header(closing="Penutup B"), [self.line()])
        self.assertEqual(_defaults(u)["closing"], "Penutup B")
        services.save_quotation(u, self.header(closing="Penutup C"), [self.line()], quotation=q1)  # ubah penawaran lama
        self.assertEqual(_defaults(u)["closing"], "Penutup C")
        self.assertNotEqual(_defaults(self.users["admin"])["closing"], "Penutup C")              # per user


class SingleSeriesTests(QuotationTests):
    """Satu urutan nomor penawaran untuk semua user, apa pun cabangnya."""

    def _jkt_user(self, username="jkt", code="LK1"):
        from django.contrib.auth.models import Group

        from accounts.models import User
        from core.models import Branch
        u = User.objects.create_user(username=username, password=PASSWORD, full_name="Sales JKT",
                                     branch=Branch.objects.get(code="JKT"), sales_code=code)
        u.groups.add(Group.objects.get(name="sales"))
        return u

    def test_one_series_for_all_branches(self):
        co = CompanySetting.get(); co.quotation_next_number = 1608; co.save()
        jkt = self._jkt_user()
        d = dt.date(2026, 10, 27)
        s1, _ = services.save_quotation(self.users["sales"], self.header(date=d), [self.line()], sales_code="C")
        j1, _ = services.save_quotation(jkt, self.header(date=d), [self.line()], sales_code="LK1")
        j2, _ = services.save_quotation(jkt, self.header(date=d), [self.line()], sales_code="LK1")
        s2, _ = services.save_quotation(self.users["sales"], self.header(date=d), [self.line()], sales_code="C")
        self.assertEqual(s1.number, "1608/QTT/X/26/C")
        self.assertEqual(j1.number, "1609/QTT/X/26/LK1")        # user cabang lain melanjutkan urutan yang sama
        self.assertEqual(j2.number, "1610/QTT/X/26/LK1")
        self.assertEqual(s2.number, "1611/QTT/X/26/C")
        self.assertEqual(CompanySetting.get().quotation_next_number, 1612)
        r1 = services.revise(j1.pk, jkt)
        self.assertEqual(r1.number, "1609R1/QTT/X/26/LK1")

    def test_manual_number_checked_across_branches_and_preview(self):
        from .views import _next_preview
        co = CompanySetting.get(); co.quotation_next_number = 1; co.save()
        jkt = self._jkt_user()
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()], number="0007/QTT/X/26/C")
        self.assertEqual(q.seq, 7)
        with self.assertRaises(BusinessError):          # angka urut 7 sudah dipakai, walau user cabang lain
            services.save_quotation(jkt, self.header(), [self.line()], number="0007/QTT/X/26/LK1")
        self.assertTrue(_next_preview(jkt).startswith("8/QTT/"))
        self.assertEqual(services.revise(q.pk, jkt).number, "0007R1/QTT/X/26/C")      # nol di depan dipertahankan


class PaymentNoteMemoryTests(QuotationTests):
    def test_edit_of_older_quotation_updates_memory(self):
        from .views import _customer_info
        u = self.users["sales"]
        old, _ = services.save_quotation(u, self.header(payment_note="TT Full Amount"), [self.line()])
        services.save_quotation(u, self.header(payment_note="TT Full Amount"), [self.line()])
        services.save_quotation(u, self.header(payment_note="DP 50%, pelunasan sebelum kirim"), [self.line()], quotation=old)
        self.assertEqual(_customer_info()[str(self.customer.pk)]["terms"]["payment_note"], "DP 50%, pelunasan sebelum kirim")

    def test_new_form_flag(self):
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("quotation_create")), 'data-new="1"')
        q, _ = services.save_quotation(self.users["sales"], self.header(), [self.line()])
        self.assertContains(self.client.get(reverse("quotation_form", args=[q.pk])), 'data-new="0"')
