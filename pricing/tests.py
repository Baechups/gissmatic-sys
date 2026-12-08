import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD, Fixtures
from inventory.models import Product

from . import services
from .models import PriceListItem
from .parsers import norm_sku, parse_cp_pdf_text, parse_inovance_pdf_text, parse_siemens_pdf_text

FA_TEXT = """
No.           Material ID        MOQ Group    COO            P1 ( EUR ) FEB24
 1    6AV2123-2DB03-0AX0          1   FB      China       1               421
 4    6AV2123-2JB03-0AX0          1   FB      China       1             1.341
153 6ES7194-2AA00-0AA0   1   AL   Czech Rep    1      24
"""
INV_TEXT = """
NO   Group       Size                    TYPE        WIEGHT       NET ( RUPIAH )
1               CPU 320       Easy320-0808TN            0,231         2.588.250 bulatkan ke atas
8    MD290      1,1 KW        MD290T1.1G/1.5PB-INT        1,6         2.558.160 bulatkan ke atas
15   MD290       11 KW        MD290T11G/15PB-INT          3,3         6.770.080 bulatkan ke atas
35   MD520      110 KW        MD520-4T110S-INT           51,5        57.019.700 INDENT 12 W
"""


class ParserTests(TestCase):
    def setUp(self):
        PriceListItem.objects.all().delete()   # migrasi mengisi price list awal; uji dari kosong

    def test_siemens_pdf_rows(self):
        rows = parse_siemens_pdf_text(FA_TEXT, "FA")
        self.assertEqual([r["sku"] for r in rows], ["6AV2123-2DB03-0AX0", "6AV2123-2JB03-0AX0", "6ES7194-2AA00-0AA0"])
        self.assertEqual(rows[1]["price"], Decimal("1341"))   # titik = pemisah ribuan
        self.assertEqual(rows[2]["coo"], "Czech Rep")
        self.assertTrue(all(r["currency"] == "EUR" for r in rows))

    def test_cp_terbaru_pdf_rows(self):
        # NO | Material ID | MOQ | PRC GROUP | P1 OLD | P1 ... | P1 (EUR) | NAIK
        text = (
            "NO         Material ID    MOQ   GROUP   P1 OLD 2025   P1 08des25   P1 03JUN26 ( EUR )   NAIK\n"
            " 1   3RA1921-1D           10     C2           48,9          54,0                59,3      1,10\n"
            " 2   3RT1266-6AP36         1     C2        1.616,2            -             1.962,6   #DIV/0!\n"
            "116  3RG9002-0DB00         1     CK                                          350,0    #DIV/0!\n"
            "1802 LZX:PT570730          1     (L            7,0           7,6                 9,0      1,19\n"
        )
        rows = parse_cp_pdf_text(text, "CP")
        d = {r["sku"]: r for r in rows}
        self.assertEqual(set(d), {"3RA1921-1D", "3RT1266-6AP36", "3RG9002-0DB00", "LZX:PT570730"})
        self.assertEqual(d["3RA1921-1D"]["price"], Decimal("59.3"))        # harga EUR, bukan NAIK
        self.assertEqual(d["3RT1266-6AP36"]["price"], Decimal("1962.6"))   # abaikan sel '-'
        self.assertEqual(d["3RG9002-0DB00"]["price"], Decimal("350.0"))    # sel OLD/08des kosong
        self.assertEqual(d["LZX:PT570730"]["price"], Decimal("9.0"))       # SKU ber-':'
        self.assertTrue(all(r["currency"] == "EUR" for r in rows))

    def test_inovance_pdf_rows_keep_dots_in_type(self):
        rows = parse_inovance_pdf_text(INV_TEXT, "INOVANCE")
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["price"], Decimal("2588250"))
        self.assertEqual(rows[0]["currency"], "SGD")
        self.assertNotEqual(norm_sku(rows[1]["sku"]), norm_sku(rows[2]["sku"]))  # MD290T1.1G ≠ MD290T11G
        self.assertEqual(rows[3]["note"], "INDENT 12 W")

    def test_sell_price_rounds_up(self):
        self.assertEqual(services.sell_price(Decimal("421"), "EUR", 17300, Decimal("1.3"), 1000), Decimal("9469000"))
        self.assertEqual(services.sell_price(Decimal("2588250"), "SGD", 17300, Decimal("1.1"), 1000), Decimal("2848000"))
        self.assertEqual(services.sell_price(Decimal("100"), "EUR", 17300, 1, 1000), Decimal("1730000"))

    def test_level_factor_matches_cal_sheet(self):
        from .levels import level_factor
        p1 = Decimal("2039")
        def eur(level, minus=0):
            return (p1 * level_factor(level, minus)).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
        self.assertEqual(eur(2), Decimal("1937.05"))
        self.assertEqual(eur(4), Decimal("1748.19"))
        self.assertEqual(eur(18), Decimal("852.55"))
        self.assertEqual(eur(1, Decimal("0.5")), Decimal("2028.81"))
        self.assertEqual(eur(13, Decimal("1.5")), Decimal("1085.27"))
        self.assertEqual(eur(1, 3), Decimal("1977.83"))
        self.assertEqual((eur(1) * 20700), Decimal("42207300.00"))
        # file JKT: "Up 3% P9" → FP 1,03 × 0,95^8 = 0,683
        self.assertEqual(level_factor(9, 0, 5, 3).quantize(Decimal("0.001")), Decimal("0.683"))

    def test_minus_choices_up_to_60(self):
        from .levels import MINUS, level_factor
        keys = [k for k, _ in MINUS]
        self.assertIn("9.5", keys)
        self.assertIn("60", keys)
        self.assertEqual(dict(MINUS)["60"], "−60%")
        self.assertEqual(level_factor(1, 60), Decimal("0.4"))   # PNET−60%

    def test_import_idempotent_and_updates(self):
        rows = parse_siemens_pdf_text(FA_TEXT, "FA")
        r1 = services.import_rows(rows)
        self.assertEqual((r1["created"], r1["updated"]), (3, 0))
        r2 = services.import_rows(rows)
        self.assertEqual((r2["created"], r2["updated"], r2["unchanged"]), (0, 0, 3))
        rows[0]["price"] = Decimal("450")
        r3 = services.import_rows(rows, dry_run=True)
        self.assertEqual(r3["updated"], 1)
        self.assertEqual(PriceListItem.objects.get(sku_key=norm_sku("6AV2123-2DB03-0AX0")).price, Decimal("421"))
        services.import_rows(rows)
        self.assertEqual(PriceListItem.objects.get(sku_key=norm_sku("6AV2123 2DB03 0AX0")).price, Decimal("450"))


class PriceInSalesTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        PriceListItem.objects.all().delete()
        services.import_rows(parse_siemens_pdf_text(FA_TEXT, "FA") + parse_inovance_pdf_text(INV_TEXT, "INV"))
        Product.objects.create(sku="6AV2123-2DB03-0AX0", name="KTP400", unit="pcs")

    def test_search_returns_p1_and_pricelist_only_items(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("product_search"), {"q": "6AV2123"}).json()["results"]
        by = {x["sku"]: x for x in r}
        self.assertEqual(by["6AV2123-2DB03-0AX0"]["pl"]["p1"], "421")
        self.assertTrue(by["6AV2123-2JB03-0AX0"]["new"])          # belum di katalog
        r = self.client.get(reverse("product_search"), {"q": "MD290T1.1"}).json()["results"]
        self.assertEqual(r[0]["pl"]["cur"], "SGD")

    def test_gudang_cannot_see_pricelist(self):
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("pricelist")).status_code, 403)
        self.client.login(username="sales", password=PASSWORD)
        from core.models import CompanySetting
        co = CompanySetting.get(); co.price_round_to = 1000; co.save()
        r = self.client.get(reverse("pricelist"), {"q": "6AV2123-2DB03", "kurs": "17300", "level": "4", "minus": "1"})
        self.assertContains(r, "6,183,000.00")
        self.assertContains(r, "P4 −1%")
        r = self.client.get(reverse("pricelist"), {"q": "6AV2123-2DB03", "kurs": "17300", "level": "0", "faktor": "1.3"})
        self.assertContains(r, "9,469,000.00")
        self.assertEqual(self.client.get(reverse("pricelist_upload")).status_code, 403)  # unggah hanya Admin/Owner

    def test_sale_with_pricelist_item_shipping_and_factor(self):
        self.client.login(username="sales", password=PASSWORD)
        data = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "eur_rate": "17300", "price_factor": "1.3", "shipping_cost": "150000",
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": "6AV2123-2JB03-0AX0", "lines-0-qty": "2", "lines-0-unit_price": "30158000",
                "lines-0-discount_percent": "0", "lines-0-list_price": "1341", "lines-0-list_currency": "EUR",
                "lines-0-price_factor": "1.3", "action": "confirm"}
        r = self.client.post(reverse("sale_create"), data)
        self.assertEqual(r.status_code, 302)
        from sales.models import Sale
        s = Sale.objects.get()
        self.assertEqual(s.status, Sale.CONFIRMED)   # barang indent (stok 0) boleh dikonfirmasi
        self.assertTrue(Product.objects.filter(sku="6AV2123-2JB03-0AX0").exists())   # dibuat otomatis
        line = s.lines.get()
        self.assertEqual((line.list_price, line.list_currency, line.price_factor), (Decimal("1341"), "EUR", Decimal("1.3")))
        self.assertEqual(s.shipping_cost, Decimal("150000"))
        self.assertEqual(s.total, Decimal("60316000") + Decimal("150000"))
        from invoicing.services import create_invoice
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate(), tax_enabled=True, tax_rate=Decimal("11"))
        s.refresh_from_db()
        self.assertEqual(s.taxable_amount, Decimal("60466000"))
        self.assertEqual(s.tax_amount, Decimal("6651260"))
        r = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(r, "Freight")

    def test_quotation_shipping_and_convert_creates_pricelist_product(self):
        from quotations import services as qs
        h = {"date": timezone.localdate(), "customer": self.customer, "customer_name": "PT X", "subject": "Q",
             "brand": "SIEMENS", "intro": "x", "city": "Surabaya", "signer_name": "P", "shipping_cost": Decimal("75000"),
             "eur_rate": Decimal("17300"), "price_factor": Decimal("1.2")}
        q, _ = qs.save_quotation(self.users["sales"], h, [
            {"product": None, "type_code": "MD520-4T110S-INT", "qty": 1, "unit_price": 68424000,
             "list_price": Decimal("57019700"), "list_currency": "SGD", "price_factor": Decimal("1.2")},
            {"product": None, "type_code": "JASA-SETTING", "qty": 1, "unit_price": 500000}])
        self.assertEqual(q.grand_total, q.subtotal + Decimal("75000"))
        self.client.login(username="sales", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("quotation_detail", args=[q.pk])), "ONGKOS KIRIM")  # ongkir tidak dicetak (v1.9.30)
        sale, skipped, _ = qs.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        self.assertEqual(skipped, [])                                 # JASA-SETTING (diawali JASA) tetap jasa / non-stok
        self.assertTrue(sale.lines.get(product__sku="MD520-4T110S-INT").product.track_stock)
        self.assertFalse(sale.lines.get(product__sku="JASA-SETTING").product.track_stock)
        self.assertEqual(sale.shipping_cost, Decimal("75000"))

    def test_sale_form_shows_price_calc_only_for_pricelist_roles(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create"))
        self.assertContains(r, "P1 · Harga")
        self.assertContains(r, "js-lvl-state")
        self.assertContains(r, 'id="id_price_level"')
        self.assertContains(r, 'id="id_eur_rate"')


class KursSavedTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_admin_kurs_is_saved_sales_is_not(self):
        from core.models import CompanySetting
        self.client.login(username="sales", password=PASSWORD)
        self.client.get(reverse("pricelist"), {"kurs": "19000"})
        self.assertNotEqual(CompanySetting.get().eur_rate, Decimal("19000"))
        self.client.login(username="admin", password=PASSWORD)
        # v1.10.88: link dari luar (tanpa asal halaman ERP / lintas situs) hanya menghitung, tidak menyimpan kurs
        self.client.get(reverse("pricelist"), {"kurs": "20300"})
        self.client.get(reverse("pricelist"), {"kurs": "20300"}, headers={"sec-fetch-site": "cross-site"})
        self.client.get(reverse("pricelist"), {"kurs": "20300"}, headers={"referer": "https://jahat.example/x"})
        self.assertNotEqual(CompanySetting.get().eur_rate, Decimal("20300"))
        r = self.client.get(reverse("pricelist"), {"kurs": "20300"}, headers={"sec-fetch-site": "same-origin"})
        self.assertContains(r, "disimpan")
        co = CompanySetting.get()
        self.assertEqual(co.eur_rate, Decimal("20300"))
        self.assertIsNotNone(co.eur_rate_updated_by)
        self.client.logout()
        self.client.login(username="sales", password=PASSWORD)
        self.assertContains(self.client.get(reverse("pricelist")), 'value="20300"')
