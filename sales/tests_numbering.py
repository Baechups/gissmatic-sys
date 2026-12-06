"""Nomor penjualan (SO) & surat jalan bisa diketik — usulan dari nomor terakhir cabang; daftar urut waktu dibuat."""
import uuid

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Branch
from core.numbering import next_after
from core.tests_base import PASSWORD

from . import services
from .models import Sale
from .tests import SaleMixin


class NumberingTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")

    def test_next_after_rules(self):
        self.assertEqual(next_after("SO-202610-0018"), "SO-202610-0019")       # periode 202610 bukan urutan
        self.assertEqual(next_after("INV/SBY/0156/X/26"), "INV/SBY/0157/X/26")
        self.assertEqual(next_after("GIS-JKT/2026/0042"), "GIS-JKT/2026/0043")
        self.assertEqual(next_after("GIS26.08JKT-000115"), "GIS26.08JKT-000116")
        self.assertEqual(next_after("169/GIS/X/26/RN"), "170/GIS/X/26/RN")
        self.assertEqual(next_after("SO-202610-0018", lambda n: n == "SO-202610-0019"), "SO-202610-0020")
        self.assertEqual(next_after(""), "")

    def post(self, number, **kw):
        d = {"token": str(uuid.uuid4()), "number": number, "date": timezone.localdate().isoformat(),
             "customer": self.customer.pk, "warehouse": self.gsby.pk, "customer_po": "", "notes": "", "shipping_cost": "0",
             "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
             "lines-0-product": self.product.sku, "lines-0-qty": "1", "lines-0-unit_price": "1000",
             "lines-0-discount_percent": "0"}
        d.update(kw)
        return self.client.post(reverse("sale_create"), d)

    def test_sale_number_typed_suggested_per_branch_and_unique(self):
        """v1.10.8: nomor pesanan POGIS{cabang}-{urut}-{bulan}-{tahun}-{kode sales}, urut per cabang."""
        self.users["sales"].sales_code = "LK2/C"
        self.users["sales"].save(update_fields=["sales_code"])
        self.client.login(username="sales", password=PASSWORD)      # sales cabang SBY
        today = timezone.localdate()
        mmyy = f"-{today:%m}-{today:%y}"
        auto = f"POGISSBY-001{mmyy}-LK2/C"
        self.assertEqual(self.client.get(reverse("sale_create")).context["header"]["number"].value(), auto)
        self.assertEqual(self.post("169/GIS/X/26").status_code, 302)
        s1 = Sale.objects.get()
        self.assertEqual(s1.number, "169/GIS/X/26")
        self.assertEqual(self.client.get(reverse("sale_create")).context["header"]["number"].value(), auto)
        r = self.post("169/gis/x/26")                               # dobel ditolak
        self.assertEqual(Sale.objects.count(), 1)
        self.assertContains(r, "sudah dipakai")
        self.post("")                                               # kosong → nomor otomatis POGIS
        self.assertEqual(Sale.objects.order_by("-id").first().number, auto)
        self.assertEqual(services.suggest_number(self.sby.pk, code="SS/C"), f"POGISSBY-002{mmyy}-SS/C")   # urut per cabang
        self.assertEqual(services.suggest_number(self.jkt.pk), f"POGISJKT-001{mmyy}")        # cabang lain, tanpa kode
        # draft bisa diganti nomornya lewat form ubah
        r = self.client.post(reverse("sale_form", args=[s1.pk]), {**{k: v for k, v in {
            "number": "171/GIS/X/26", "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
            "warehouse": self.gsby.pk, "customer_po": "", "notes": "", "shipping_cost": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.product.sku, "lines-0-qty": "1", "lines-0-unit_price": "1000",
            "lines-0-discount_percent": "0"}.items()}})
        s1.refresh_from_db()
        self.assertEqual(s1.number, "171/GIS/X/26")
        # daftar: terbaru dibuat di atas
        page = self.client.get(reverse("sale_list")).context["page"]
        self.assertEqual(page[len(page) - 1].pk, s1.pk)

    def test_renumber_confirmed_until_invoice_and_delivery_number(self):
        """Nomor pesanan & nomor SJ terpisah (v1.10.8); nomor pesanan terkunci setelah invoice."""
        from delivery.services import suggest_number as sj_suggest
        from invoicing.services import create_invoice
        s = self.make_sale(qty="2")
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="admin", password=PASSWORD)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "ubah nomor")
        self.client.post(reverse("sale_renumber", args=[s.pk]), {"number": "SO-SBY-0001"})
        s.refresh_from_db()
        self.assertEqual(s.number, "SO-SBY-0001")
        # surat jalan: nomor diketik sendiri → nomor pesanan tetap
        self.client.login(username="gudang", password=PASSWORD)
        line = s.lines.get()
        today = timezone.localdate()
        auto = f"GIS{today:%y}.{today:%m}SBY-"
        self.assertEqual(self.client.get(reverse("delivery_create", args=[s.pk])).context["header"]["number"].value(), auto + "000001")
        r = self.client.post(reverse("delivery_create", args=[s.pk]), {
            "token": str(uuid.uuid4()), "number": "169/GIS/X/26/RN", "date": today.isoformat(),
            "warehouse": self.gsby.pk, "ship_to_name": "PT X", f"qty-{line.pk}": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(s.deliveries.get().number, "169/GIS/X/26/RN")
        s.refresh_from_db()
        self.assertEqual(s.number, "SO-SBY-0001")
        self.assertEqual(sj_suggest(s), auto + "000001")
        # setelah ada invoice nomor penjualan terkunci
        create_invoice(s.pk, self.users["admin"], timezone.localdate(), number="INV-1")
        self.client.login(username="admin", password=PASSWORD)
        self.client.post(reverse("sale_renumber", args=[s.pk]), {"number": "LAIN"})
        s.refresh_from_db()
        self.assertEqual(s.number, "SO-SBY-0001")

    def test_suggestion_continues_custom_format_not_newest_auto(self):
        """Nomor lama diganti ke format sendiri (GIS-SBY-0001/0002) → usulan berikutnya GIS-SBY-0003,
        walau transaksi terbaru masih bernomor otomatis SO-202610-0019."""
        from core.numbering import pick_last
        self.assertEqual(pick_last(["SO-202610-0019", "SO-202610-0017", "GIS-SBY-0002", "GIS-SBY-0001"]), "GIS-SBY-0002")
        self.assertEqual(pick_last(["SO-202610-0019", "SO-202610-0018"]), "SO-202610-0019")
        s1, s2, s3 = (self.make_sale() for _ in range(3))
        for s in (s1, s2, s3):
            s.branch = self.sby
            s.save(update_fields=["branch"])
        services.confirm_sale(s1.pk, self.users["sales"])
        services.renumber(s1.pk, self.users["admin"], "GIS-SBY-0001")
        self.assertTrue(services.suggest_number(self.sby.pk).startswith("POGISSBY-"))

    def test_convert_quotation_and_copy_use_branch_suggestion(self):
        """'Jadikan penjualan' dari penawaran & 'Salin ke draft baru' juga memakai nomor POGIS + kode marketing."""
        from decimal import Decimal

        from quotations import services as qsv
        from quotations import tests as qt
        self.users["sales"].sales_code = "LK2/C"
        self.users["sales"].save(update_fields=["sales_code"])
        s = self.make_sale()
        s.branch = self.sby
        s.save(update_fields=["branch"])
        services.confirm_sale(s.pk, self.users["sales"])
        today = timezone.localdate()
        mmyy = f"-{today:%m}-{today:%y}"
        services.renumber(s.pk, self.users["admin"], f"POGISSBY-004{mmyy}-SS/C")
        h = qt.QuotationTests.header(self)
        q, _ = qsv.save_quotation(self.users["sales"], h, [{"product": self.product, "type_code": "PLC-1", "description": "PLC",
                                                            "qty": Decimal("1"), "uom": "PC", "unit_price": Decimal("1000")}])
        sale, _, _ = qsv.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertEqual(sale.number, f"POGISSBY-005{mmyy}-LK2/C")
        self.assertEqual(services.copy_to_draft(sale.pk, self.users["sales"]).number, f"POGISSBY-006{mmyy}-LK2/C")

    def test_sj_number_own_sequence(self):
        """v1.10.8: nomor SJ urut sendiri GIS{yy}.{mm}{cabang}-000001, tidak ikut nomor pesanan (dua arah)."""
        from decimal import Decimal

        from delivery.services import create_delivery, update_delivery
        from invoicing.services import create_invoice
        s = self.make_sale(qty="3")
        services.confirm_sale(s.pk, self.users["sales"])
        today = timezone.localdate()
        auto = f"GIS{today:%y}.{today:%m}SBY-"
        other = self.make_sale()                                    # pesanan lama bernomor format SJ
        services.confirm_sale(other.pk, self.users["sales"])
        services.renumber(other.pk, self.users["admin"], auto + "000010")
        line = s.lines.get()
        one = [{"sale_line": line, "qty": Decimal("1"), "serial_numbers": ""}]
        d1, _ = create_delivery(self.users["gudang"], s.pk, {"date": today}, one)
        d2, _ = create_delivery(self.users["gudang"], s.pk, {"date": today}, one)
        self.assertEqual((d1.number, d2.number), (auto + "000011", auto + "000012"))   # lanjut, tidak kembar dgn pesanan lama
        old = s.number
        services.renumber(s.pk, self.users["admin"], "POGISSBY-099-01-26-X")       # ganti nomor pesanan → SJ tetap
        d1.refresh_from_db()
        self.assertEqual(d1.number, auto + "000011")
        update_delivery(self.users["gudang"], d1.pk, {"number": "SJ-MANUAL-1"}, [{**one[0]}])   # ganti nomor SJ → pesanan tetap
        s.refresh_from_db()
        self.assertEqual(s.number, "POGISSBY-099-01-26-X")
        self.assertNotEqual(old, s.number)
        # setelah invoice nomor SJ tetap bisa diganti
        create_invoice(s.pk, self.users["sales"], today, delivery_id=d1.pk)
        self.client.login(username="gudang", password=PASSWORD)
        page = self.client.get(reverse("delivery_edit", args=[d1.pk]))
        self.assertFalse(page.context["header"].fields["number"].disabled)
        self.assertNotContains(page, "nomor pesanan ikut berubah")
        update_delivery(self.users["gudang"], d1.pk, {"number": "SJ-MANUAL-2"}, [{**one[0]}])
        d1.refresh_from_db()
        self.assertEqual(d1.number, "SJ-MANUAL-2")

    def test_monthly_reset_and_continue_after_typed(self):
        import datetime as dt
        oct_, nov = dt.date(2026, 10, 5), dt.date(2026, 11, 2)
        self.assertEqual(services.suggest_number(self.sby.pk, oct_), "POGISSBY-001-10-26")
        s = self.make_sale()
        s.branch = self.sby
        s.save(update_fields=["branch"])
        services.confirm_sale(s.pk, self.users["sales"])
        services.renumber(s.pk, self.users["admin"], "POGISSBY-102-10-26-SS/C")   # diketik manual
        self.assertEqual(services.suggest_number(self.sby.pk, oct_, "LK2/C"), "POGISSBY-103-10-26-LK2/C")
        self.assertEqual(services.suggest_number(self.sby.pk, nov), "POGISSBY-001-11-26")   # ganti bulan → 001
        self.assertEqual(services.suggest_number(self.jkt.pk, oct_), "POGISJKT-001-10-26")

    def test_marketing_code_from_quotation_number(self):
        """v1.10.9: kode marketing di nomor pesanan diambil dari nomor penawaran."""
        from quotations.services import marketing_code
        self.assertEqual(marketing_code("1644/QTT/X/26/LK2/C"), "LK2/C")
        self.assertEqual(marketing_code("1645/QTT/X/26/JTM/C"), "JTM/C")
        self.assertEqual(marketing_code("356R1/QTT/X/26/J/C"), "J/C")
        self.assertEqual(marketing_code("1647/QTT/X/26"), "")
        self.assertEqual(marketing_code("SO-1"), "")

    def test_sale_from_quotation_uses_quotation_code(self):
        """Pilih QTT di form Penjualan / Jadikan penjualan / Salin → nomor POGIS berakhiran kode penawaran."""
        from decimal import Decimal

        from quotations import services as qsv
        from quotations import tests as qt
        from quotations.models import Quotation
        today = timezone.localdate()
        mmyy = f"-{today:%m}-{today:%y}"
        h = qt.QuotationTests.header(self)
        q, _ = qsv.save_quotation(self.users["sales"], h, [{"product": self.product, "type_code": "PLC-1", "description": "PLC",
                                                            "qty": Decimal("1"), "uom": "PC", "unit_price": Decimal("1000")}])
        Quotation.objects.filter(pk=q.pk).update(number="1644/QTT/X/26/LK2/C")   # sales_code user kosong
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"), {"qtt": q.pk})
        self.assertEqual(r.context["header"]["number"].value(), f"POGISSBY-001{mmyy}-LK2/C")
        q.refresh_from_db()
        sale, _, _ = qsv.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertEqual(sale.number, f"POGISSBY-001{mmyy}-LK2/C")
        self.assertEqual(services.copy_to_draft(sale.pk, self.users["sales"]).number, f"POGISSBY-002{mmyy}-LK2/C")
