"""Barang 1 set (v1.10.56): baris set + komponen dari katalog — stok, Ready/Indent, konversi, revisi, cetakan."""
import datetime as dt
import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core import sets
from core.exceptions import BusinessError
from core.tests_base import PASSWORD, Fixtures
from inventory.models import Product, StockLevel
from inventory.services import ensure_levels, record_opening

from . import project, services
from .models import Sale, SaleLine


class BarangSetTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.holder = Product.objects.create(sku="3SU1500-0AA10-0AA0", name="holder, 3-way", unit="pcs")
        ensure_levels(cls.holder)
        record_opening(cls.holder, cls.gsby, Decimal("5"), cls.users["gudang"])

    def stock(self, p):
        return StockLevel.objects.get(product=p, warehouse=self.gsby).qty

    def header(self):
        return {"date": timezone.localdate(), "customer": self.customer, "warehouse": self.gsby,
                "tax_enabled": False, "customer_po": "", "notes": ""}

    def set_lines(self, qty="4"):
        # 1 set = KBL-1 (barang utama, harga set) + 1 PLC-1 + 2 holder
        return [{"product": self.product2, "qty": Decimal(qty), "unit_price": Decimal("257000"), "discount_percent": 0},
                {"product": self.product, "qty": Decimal("1"), "unit_price": 0, "discount_percent": 0, "per_set": 1},
                {"product": self.holder, "qty": Decimal("2"), "unit_price": 0, "discount_percent": 0, "per_set": 2}]

    def test_sale_components_stock_and_auto_indent(self):
        sale, _ = services.save_draft(self.users["sales"], self.header(), self.set_lines())
        main, plc, holder = sale.lines.all()
        self.assertEqual([l.qty for l in (main, plc, holder)], [Decimal("4"), Decimal("4"), Decimal("8")])
        self.assertEqual((plc.parent_id, holder.parent_id, main.parent_id), (main.pk, main.pk, None))
        self.assertEqual((plc.per_set, holder.per_set), (Decimal("1"), Decimal("2")))
        self.assertEqual((plc.unit_price, holder.line_total), (0, 0))
        self.assertEqual(sale.total, Decimal("1028000"))               # hanya harga set
        self.assertEqual(holder.supply, SaleLine.INDENT)                # butuh 8, stok 5 → indent per komponen
        self.assertEqual(plc.supply, SaleLine.READY)
        services.confirm_sale(sale.pk, self.users["sales"])
        self.assertEqual(self.stock(self.product2), Decimal("96"))
        self.assertEqual(self.stock(self.product), Decimal("6"))        # komponen ready ikut terpotong
        self.assertEqual(self.stock(self.holder), Decimal("5"))         # indent: berkurang saat SJ

        # holder datang → SJ komponen indent memotong stok holder
        from django.db import transaction

        from inventory.models import StockMovement
        from inventory.services import apply_movement
        with transaction.atomic():
            apply_movement(self.holder, self.gsby, Decimal("10"), StockMovement.IN, self.users["gudang"])
        from delivery.services import create_delivery
        create_delivery(self.users["gudang"], sale.pk, {"date": timezone.localdate()},
                        [{"sale_line": l, "qty": l.qty, "serial_numbers": ""} for l in sale.lines.all()])
        self.assertEqual(self.stock(self.holder), Decimal("7"))
        self.assertEqual(self.stock(self.product), Decimal("6"))        # ready tidak dipotong dua kali

        copy = services.copy_to_draft(sale.pk, self.users["sales"])
        self.assertEqual([(l.product_id, l.qty, l.parent_id is not None) for l in copy.lines.all()],
                         [(self.product2.pk, 4, False), (self.product.pk, 4, True), (self.holder.pk, 8, True)])

    def test_component_must_follow_set_line(self):
        lines = self.set_lines()[1:]
        with self.assertRaises(BusinessError):
            services.save_draft(self.users["sales"], self.header(), lines)

    def test_sale_form_groups_components_under_set(self):
        self.client.login(username="sales", password=PASSWORD)
        base = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "lines-TOTAL_FORMS": "3", "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000", "action": "save"}
        # form 0 = set, form 1 = barang biasa, form 2 = komponen form 0 (ditambahkan belakangan, tanpa harga)
        base.update({"lines-0-product": "KBL-1", "lines-0-qty": "3", "lines-0-unit_price": "257000",
                     "lines-1-product": "PLC-1", "lines-1-qty": "1", "lines-1-unit_price": "1000000",
                     "lines-2-product": self.holder.sku, "lines-2-qty": "2", "lines-2-unit_price": "",
                     "lines-2-set_of": "0"})
        r = self.client.post(reverse("sale_create"), base)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["lines"].errors)
        s = Sale.objects.get()
        self.assertEqual([(l.product_sku, l.qty, l.unit_price, bool(l.parent_id)) for l in s.lines.all()],
                         [("KBL-1", 3, 257000, False), (self.holder.sku, 6, 0, True), ("PLC-1", 1, 1000000, False)])
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertContains(r, 'name="lines-1-set_of" value="0"')   # komponen tetap terhubung saat diedit

    def test_sale_form_main_line_still_needs_price(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("sale_create"), {
            "token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
            "warehouse": self.gsby.pk, "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000", "action": "save",
            "lines-0-product": "KBL-1", "lines-0-qty": "1", "lines-0-unit_price": ""})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Sale.objects.exists())

    def quotation(self):
        from quotations import services as qs
        h = {"date": dt.date(2026, 11, 3), "customer": self.customer, "customer_name": "PT X", "subject": "Quotation",
             "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "Maria"}
        q, _ = qs.save_quotation(self.users["sales"], h, [
            {"product": self.product2, "type_code": "3SU1001-0AB40-0AA0", "description": "Illuminated pushbutton",
             "qty": 16, "unit_price": 257000, "stock_note": "READY"},
            {"product": self.holder, "type_code": "3SU1500-0AA10-0AA0", "description": "holder, 3-way",
             "qty": 1, "unit_price": 0, "per_set": 1},
            {"product": self.product, "type_code": "3SU1400-1AA10-1FA0", "description": "+ Contact module",
             "qty": 1, "unit_price": 0, "per_set": 1},
            {"product": None, "type_code": "X1", "description": "lain", "qty": 1, "unit_price": 100}])
        return q

    def test_quotation_document_merges_set(self):
        q = self.quotation()
        self.assertEqual(q.subtotal, Decimal("4112100"))
        self.assertEqual([l.qty for l in q.lines.all()], [16, 16, 16, 1])
        from quotations.docprice import document_lines
        lines, total = document_lines(q)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].type_code.splitlines(),
                         ["3SU1001-0AB40-0AA0 +", "3SU1500-0AA10-0AA0 +", "3SU1400-1AA10-1FA0"])
        self.assertEqual(lines[0].description, "Illuminated pushbutton\n+ holder, 3-way\n+ Contact module")
        self.assertEqual((lines[0].line_total, total), (Decimal("4112000"), Decimal("4112100")))
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertContains(r, "3SU1001-0AB40-0AA0 +<br>3SU1500-0AA10-0AA0")

    def test_quotation_convert_and_revise_keep_components(self):
        from quotations import services as qs
        q = self.quotation()
        rev = qs.revise(q.pk, self.users["sales"])
        self.assertEqual([(l.type_code, l.qty, l.per_set, l.parent_id is not None) for l in rev.lines.all()],
                         [(l.type_code, l.qty, l.per_set, l.parent_id is not None) for l in q.lines.all()])
        sale, _, _ = qs.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        lines = list(sale.lines.all())
        self.assertEqual([(l.product_sku, l.qty, l.per_set, l.parent_id) for l in lines[:3]],
                         [("KBL-1", 16, None, None), (self.holder.sku, 16, 1, lines[0].pk), ("PLC-1", 16, 1, lines[0].pk)])
        self.assertEqual(sale.total, Decimal("4112100"))
        merged = sets.merged(sale.lines.all(), "product_sku", "product_name")
        self.assertEqual(merged[0].product_sku, f"KBL-1 + {self.holder.sku} + PLC-1")

    def test_invoice_one_row_per_set(self):
        sale, _ = services.save_draft(self.users["sales"], self.header(), self.set_lines("2"))
        services.confirm_sale(sale.pk, self.users["sales"])
        from invoicing.services import create_invoice
        inv, _ = create_invoice(sale.pk, self.users["sales"], timezone.localdate(), tax_enabled=True,
                                tax_rate=Decimal("9"))
        from invoicing.services import invoice_lines
        rows = sets.merged(invoice_lines(sale, inv.delivery), "product_sku", "product_name", sets.PRINT_SEP)
        self.assertEqual(len(rows), 1)
        self.assertIn("holder, 3-way", rows[0].product_name)

    def test_edit_qty_recomputes_stale_indent(self):
        """v1.10.59: salinan 4 set (holder 8 → indent) diubah jadi 2 set (holder 4, stok 5) — status Indent lama yang
        terbawa dari form dihitung ulang jadi Ready; Indent yang dipilih marketing sendiri tetap."""
        sale, _ = services.save_draft(self.users["sales"], self.header(), self.set_lines())
        rows = self.set_lines("2")
        for r, l in zip(rows, sale.lines.all()):
            r["supply"] = l.supply                                      # isian form lama ikut terkirim
        self.assertEqual(rows[2]["supply"], SaleLine.INDENT)
        sale, _ = services.save_draft(self.users["sales"], self.header(), rows, sale=sale)
        self.assertEqual(sale.lines.get(product=self.holder).supply, SaleLine.READY)
        services.confirm_sale(sale.pk, self.users["sales"])
        self.assertEqual(self.stock(self.holder), Decimal("1"))         # 5 − 4

        sale2, _ = services.save_draft(self.users["sales"], self.header(), self.set_lines("1"))
        self.assertEqual(sale2.lines.get(product=self.product).supply, SaleLine.READY)
        rows = self.set_lines("2")
        rows[1]["supply"] = SaleLine.INDENT                             # diganti indent sendiri walau stok cukup
        sale2, _ = services.save_draft(self.users["sales"], self.header(), rows, sale=sale2)
        self.assertEqual(sale2.lines.get(product=self.product).supply, SaleLine.INDENT)

    def test_project_transaction_component(self):
        lines = [{"section": "material", "code": "KBL-1", "name": "Pushbutton set", "qty": Decimal("4"), "unit": "pcs",
                  "brand": "SIEMENS", "calc_price": Decimal("250000")},
                 {"section": "material", "code": self.holder.sku, "name": "holder", "qty": Decimal("2"), "unit": "pcs",
                  "brand": "", "calc_price": Decimal("999"), "per_set": Decimal("2")},
                 {"section": "service", "code": "", "name": "Instalasi", "qty": Decimal("1"), "unit": "lot",
                  "calc_price": Decimal("500000")}]
        h = {"customer": self.customer, "date": timezone.localdate(), "warehouse": self.gsby, "project_title": "Panel",
             "material_value": Decimal("1000000"), "service_value": Decimal("500000"), "tax_enabled": False}
        sale, _, warnings = project.save_project(self.users["sales"], h, lines,
                                                 [{"label": "Lunas", "basis": "total", "percent": Decimal("100"),
                                                   "condition": "", "due_days": 30}])
        main, part, svc = sale.lines.all()
        self.assertEqual((main.unit_price, part.unit_price, part.qty, part.parent_id), (250000, 0, 8, main.pk))
        self.assertEqual(part.supply, SaleLine.INDENT)                  # butuh 8, stok 5
        self.assertEqual(warnings, [])
        self.assertEqual(sale.total, Decimal("1500000"))

        # v1.10.57: Salin ke draft baru (dari transaksi project yang dibatalkan)
        services.confirm_sale(sale.pk, self.users["sales"])
        services.cancel_sale(sale.pk, self.users["sales"], "Salah input harga")
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("ptx_detail", args=[sale.pk])), "Salin ke draft baru")
        r = self.client.post(reverse("ptx_copy", args=[sale.pk]))
        new = Sale.objects.exclude(pk=sale.pk).get()
        self.assertRedirects(r, reverse("ptx_form", args=[new.pk]), fetch_redirect_response=False)
        self.assertEqual((new.kind, new.status, new.project_title, new.copied_from_id, new.total),
                         (Sale.PROJECT, Sale.DRAFT, "Panel", sale.pk, Decimal("1500000")))
        self.assertEqual([(l.product_sku, l.qty, l.unit_price, l.parent_id is not None) for l in new.lines.all()],
                         [(l.product_sku, l.qty, l.unit_price, l.parent_id is not None) for l in sale.lines.all()])
        self.assertEqual(list(new.terms.values_list("label", "percent")), [("Lunas", Decimal("100"))])
