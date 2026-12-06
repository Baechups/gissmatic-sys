"""Rekap Penawaran (v1.10.103): qty per type & per penawaran, revisi dihitung sekali, batas cabang, Excel."""
import datetime as dt
import io
from decimal import Decimal

import openpyxl
from django.test import TestCase
from django.urls import reverse

from core.models import Branch
from core.tests_base import PASSWORD

from . import recap, services
from .models import Quotation, QuotationLine
from . import tests as base


class RecapTests(base.QuotationTests):
    # hanya pembantu (header/line/setUpTestData) yang dipakai; tes induk tidak diulang di sini
    for _n in [n for n in dir(base.QuotationTests) if n.startswith("test_")]:
        locals()[_n] = None
    del _n

    def q(self, number, lines, date=dt.date(2026, 10, 22), status=None, **kw):
        q, _ = services.save_quotation(self.users["sales"], self.header(date=date, **kw), lines, number=number)
        if status:
            services.set_status(q.pk, status, self.users["sales"])
        return q

    @staticmethod
    def nums(resp):
        """Nomor penawaran yang tampil di tab Per pelanggan."""
        return sorted({n["number"] for c in resp.context["page"] for x in c["items"] for n in x["quotes"]})

    def world(self):
        from sales.models import Customer
        self.kayu = Customer.objects.create(name="PT Kayu Lestari Indonesia", phone="-", address="Probolinggo")
        self.halmar = Customer.objects.create(name="PT Halmar Indonesia", phone="-", address="Bogor")
        self.a = self.q("1601/QTT/X/26/C", [self.line(qty=Decimal("2")),
                                            self.line(product=self.product2, type_code="KBL-1", qty=Decimal("5"), uom="M")],
                        status="accepted", customer_name="PT Kayu Lestari", customer=self.kayu)
        self.b = self.q("1602/QTT/X/26/C", [self.line(qty=Decimal("3"))], status="sent", customer_name="PT Halmar", customer=self.halmar)
        self.c = self.q("1603/QTT/X/26/C", [self.line(qty=Decimal("4")),
                                            self.line(product=None, type_code="luar-1", qty=Decimal("7"))],
                        status="rejected", customer_name="PT. HALMAR (surat)", customer=self.halmar)
        # penawaran direvisi: asli qty 1, R1 qty 6 → hanya R1 yang dihitung
        self.d = self.q("1604/QTT/X/26/C", [self.line(qty=Decimal("1"))], customer_name="PT Revisi")
        self.d1 = services.revise(self.d.pk, self.users["sales"])
        self.d1.lines.update(qty=Decimal("6"))
        Quotation.objects.filter(pk=self.d1.pk).update(date=dt.date(2026, 10, 25))     # revisi bertanggal hari ini → geser ke rentang
        # di luar rentang: tidak ikut
        self.old = self.q("1500/QTT/VIII/26/C", [self.line(qty=Decimal("50"))], date=dt.date(2026, 8, 30))
        # baris jasa tidak ikut
        self.e = self.q("1606/QTT/X/26/C", [self.line(qty=Decimal("1")), self.line(product=None, type_code="JASA", qty=Decimal("1"))])
        QuotationLine.objects.filter(quotation=self.e, type_code="JASA").update(section=QuotationLine.SERVICE)

    def in_range(self):
        return Quotation.objects.filter(date__gte=dt.date(2026, 9, 1), date__lte=dt.date(2026, 10, 31))

    def test_customers_group_types_per_customer(self):
        self.world()
        cs = recap.build(self.in_range())["customers"]
        self.assertEqual([c["name"] for c in cs], ["PT Halmar Indonesia", "PT Kayu Lestari Indonesia", "PT Pelanggan"])   # abjad
        hal = cs[0]                                  # dua ejaan nama di surat, satu pelanggan
        self.assertEqual((hal["n_quotes"], hal["n_types"], hal["offered"], hal["accepted"], hal["open"], hal["rejected"]),
                         (2, 2, Decimal("14"), Decimal("0"), Decimal("3"), Decimal("11")))
        plc = next(x for x in hal["items"] if x["type"] == "PLC-1")
        self.assertEqual((plc["offered"], plc["open"], plc["rejected"], [n["number"] for n in plc["quotes"]], plc["stock"]),
                         (Decimal("7"), Decimal("3"), Decimal("4"), [self.b.number, self.c.number], Decimal("10")))
        # jumlah per pelanggan = jumlah per barang
        total = sum((x["offered"] for c in cs for x in c["items"] if x["type"] == "PLC-1"), Decimal(0))
        self.assertEqual(total, next(x["offered"] for x in recap.build(self.in_range())["items"] if x["type"] == "PLC-1"))
        self.assertEqual([recap.unit_key(u) for u in ("MTR", "meter", "M", "Mtrs")], ["M"] * 4)

    def test_group_of(self):
        self.assertEqual([recap.group_of(s) for s in ("draft", "sent", "accepted", "rejected")],
                         ["open", "open", "accepted", "rejected"])

    def test_build_counts_per_type_and_latest_revision_only(self):
        self.world()
        data = recap.build(self.in_range())
        items = {x["type"]: x for x in data["items"]}
        self.assertEqual(sorted(items), ["KBL-1", "PLC-1", "luar-1"])
        plc = items["PLC-1"]
        # a 2 (disetujui) + b 3 (terkirim) + c 4 (ditolak) + d R1 6 (draft; asli qty 1 tidak dihitung) + e 1 (draft)
        self.assertEqual((plc["offered"], plc["accepted"], plc["open"], plc["rejected"], plc["n_quotes"]),
                         (Decimal("16"), Decimal("2"), Decimal("10"), Decimal("4"), 5))
        self.assertEqual((plc["stock"], plc["stock_parts"], plc["need"]), (Decimal("10"), "JKT 0 · SBY 10", Decimal("10")))
        self.assertEqual((items["luar-1"]["stock"], items["luar-1"]["offered"]), (None, Decimal("7")))   # di luar katalog
        self.assertEqual(data["items"][0]["type"], "PLC-1")                    # urut qty ditawarkan terbanyak
        self.assertEqual(data["n_quotes"], 5)
        self.assertEqual(data["totals"]["offered"], Decimal("28"))             # 16 + 5 + 7
        numbers = [r["number"] for r in data["rows"]]
        self.assertIn(self.d1.number, numbers)
        self.assertNotIn(self.d.number, numbers)                               # asli sudah digantikan R1
        self.assertNotIn("JASA", [r["type"] for r in data["rows"]])

    def test_stock_excludes_inactive_warehouses(self):
        from core.models import Warehouse
        from inventory.models import StockLevel
        self.world()
        StockLevel.objects.update_or_create(product=self.product, warehouse=self.gjkt, defaults={"qty": Decimal("50")})
        st = recap._stock([self.product.pk])[self.product.pk]
        self.assertEqual((st["total"], st["by"]), (Decimal("60"), {"JKT": Decimal("50"), "SBY": Decimal("10")}))
        Warehouse.objects.filter(pk=self.gjkt.pk).update(is_active=False)              # gudang nonaktif tidak dihitung
        plc = next(x for x in recap.build(self.in_range())["items"] if x["type"] == "PLC-1")
        self.assertEqual((plc["stock"], plc["stock_parts"], plc["need"], plc["low"]), (Decimal("10"), "SBY 10", Decimal("10"), False))
        self.q("1610/QTT/X/26/C", [self.line(qty=Decimal("1"), uom="pcs")])             # Belum jadi 11 > stok 10
        plc = next(x for x in recap.build(self.in_range())["items"] if x["type"] == "PLC-1")
        self.assertEqual((plc["need"], plc["low"], plc["uom"], plc["mixed"]), (Decimal("11"), True, "PC", False))   # PC = pcs

    def test_accepted_original_beats_later_draft_revision(self):
        """Penawaran yang sudah jadi pesanan lalu direvisi (draft): qty tetap Disetujui, tidak pindah ke Belum."""
        self.world()
        r1 = services.revise(self.a.pk, self.users["sales"])
        Quotation.objects.filter(pk=r1.pk).update(date=dt.date(2026, 10, 26))
        rows = [r for r in recap.build(self.in_range())["rows"] if r["customer"] == "PT Kayu Lestari"]
        self.assertEqual({(r["number"], r["status"]) for r in rows}, {(self.a.number, "Disetujui")})
        self.assertEqual([recap.unit_key(u) for u in ("pc", "PCS", "Pcs.", "", None, "M")], ["PC", "PC", "PC", "", "", "M"])

    def test_project_quotation_set_component_and_mixed_units(self):
        self.world()
        # e jadi penawaran project: materialnya ikut, jasanya tidak, tautan ke halaman project
        Quotation.objects.filter(pk=self.e.pk).update(kind=Quotation.PROJECT)
        # komponen barang 1 set = baris biasa → dihitung per type-nya sendiri
        head = self.a.lines.get(type_code="PLC-1")
        QuotationLine.objects.filter(quotation=self.a, type_code="KBL-1").update(parent=head, per_set=Decimal("2.5"))
        # type yang sama ditawarkan dengan satuan lain
        self.q("1607/QTT/X/26/C", [self.line(product=self.product2, type_code="kbl-1", qty=Decimal("2"), uom="ROLL")])
        data = recap.build(self.in_range())
        kbl = next(x for x in data["items"] if x["type"].upper() == "KBL-1")
        self.assertEqual((kbl["offered"], kbl["uom"], kbl["mixed"], kbl["low"]), (Decimal("7"), "M / ROLL", True, False))
        self.assertEqual([r["project"] for r in data["rows"] if r["number"] == self.e.number], [True])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("offer_recap"), {"date_from": "2026-09-01", "date_to": "2026-10-31"})
        self.assertContains(r, reverse("project_detail", args=[self.e.pk]))
        self.assertNotContains(r, "JASA")

    def test_revision_by_other_branch_still_replaces_original(self):
        """Revisi yang dibuat user cabang lain (cabangnya ikut pembuat) tetap menggantikan penawaran asal."""
        self.world()
        jkt = Branch.objects.get(code="JKT")
        Quotation.objects.filter(pk=self.d1.pk).update(branch=jkt)
        sby = Quotation.objects.filter(branch=self.sby)
        rows = recap.build(self.in_range(), visible=self.in_range() & sby)["rows"]
        self.assertEqual([r for r in rows if r["customer"] == "PT Revisi"], [])      # asli sudah digantikan → tidak tampil
        rows = recap.build(self.in_range(), visible=self.in_range().filter(branch=jkt))["rows"]
        self.assertEqual([(r["number"], r["qty"]) for r in rows], [(self.d1.number, Decimal("6"))])

    def test_type_link_is_exact_and_keeps_search(self):
        self.world()
        self.q("1608/QTT/X/26/C", [self.line(product=None, type_code="PLC-10", qty=Decimal("9"))], customer_name="PT Halmar")
        rows = recap.build(self.in_range(), type_code=" plc-1 ")["rows"]
        self.assertEqual({r["type"] for r in rows}, {"PLC-1"})                       # PLC-10 tidak ikut
        rows = recap.build(self.in_range(), type_code="PLC-1", q="halmar")["rows"]
        self.assertEqual(sorted(r["number"] for r in rows), [self.b.number, self.c.number])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("offer_recap"), {"date_from": "2026-09-01", "date_to": "2026-10-31", "q": "halmar",
                                                     "tab": "items"})
        self.assertContains(r, 'href="?date_from=2026-09-01&amp;date_to=2026-10-31&amp;q=halmar&amp;tab=customers&amp;type=PLC-1"')
        self.assertContains(r, "q=halmar")
        r = self.client.get(reverse("offer_recap"), {"date_from": "2026-09-01", "date_to": "2026-10-31", "type": "PLC-1"})
        self.assertContains(r, "Type: PLC-1")
        self.assertEqual({x["type"] for c in r.context["page"] for x in c["items"]}, {"PLC-1"})

    def test_excel_text_never_becomes_formula(self):
        self.q("1609/QTT/X/26/C", [self.line(product=None, type_code="=1+1", qty=Decimal("1"))], customer_name="=HYPERLINK(\"x\")")
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("offer_recap"), {"date_from": "2026-09-01", "date_to": "2026-10-31", "export": "xlsx"})
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual((wb["Per barang"]["A7"].value, wb["Per barang"]["A7"].data_type), ("=1+1", "s"))
        self.assertEqual([(c.value, c.data_type) for c in wb["Rincian"][7][2:4]], [('=HYPERLINK("x")', "s"), ("=1+1", "s")])

    def test_revision_outside_range_keeps_the_one_inside(self):
        self.world()
        Quotation.objects.filter(pk=self.d1.pk).update(date=dt.date(2026, 11, 5))     # R1 dibuat bulan berikutnya
        rows = recap.build(self.in_range())["rows"]
        got = [(r["number"], r["qty"]) for r in rows if r["customer"] == "PT Revisi"]
        self.assertEqual(got, [(self.d.number, Decimal("1"))])                 # Sep–Okt tetap memuat yang asli

    def test_status_and_search_filters(self):
        self.world()
        acc = recap.build(self.in_range(), status="accepted")
        self.assertEqual([(r["number"], r["type"]) for r in acc["rows"]],
                         [(self.a.number, "PLC-1"), (self.a.number, "KBL-1")])
        self.assertEqual({x["type"]: x["offered"] for x in acc["items"]}, {"PLC-1": Decimal("2"), "KBL-1": Decimal("5")})
        hal = recap.build(self.in_range(), q="halmar indonesia")        # nama di data pelanggan, bukan ejaan di surat
        self.assertEqual(sorted({r["number"] for r in hal["rows"]}), [self.b.number, self.c.number])
        self.assertEqual([r["type"] for r in recap.build(self.in_range(), q="LUAR")["rows"]], ["luar-1"])
        self.assertEqual(recap.build(self.in_range(), q="tidak-ada")["rows"], [])

    def test_page_tabs_filters_and_menu(self):
        self.world()
        self.client.login(username="gudang", password=PASSWORD)          # gudang boleh melihat (sales.view)
        url = reverse("offer_recap")
        base = {"date_from": "2026-09-01", "date_to": "2026-10-31"}
        r = self.client.get(url, base)                                   # bawaan: tab Per pelanggan (v1.10.104)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Rekap Penawaran")
        self.assertContains(r, 'href="/penawaran/rekap/"')               # menu samping
        self.assertEqual((r.context["tab"], [c["name"] for c in r.context["page"]]),
                         ("customers", ["PT Halmar Indonesia", "PT Kayu Lestari Indonesia", "PT Pelanggan"]))
        self.assertEqual((r.context["n_quotes"], r.context["n_items"], r.context["n_customers"]), (5, 3, 3))
        self.assertNotContains(r, "43.054.000")                          # tanpa harga
        self.assertNotContains(r, "Rincian per penawaran")
        r = self.client.get(url, {**base, "tab": "items"})
        self.assertEqual([x["type"] for x in r.context["page"]], ["PLC-1", "luar-1", "KBL-1"])
        r = self.client.get(url, {**base, "status": "rejected"})
        self.assertEqual([(c["name"], [(x["type"], x["rejected"]) for x in c["items"]]) for c in r.context["page"]],
                         [("PT Halmar Indonesia", [("luar-1", Decimal("7")), ("PLC-1", Decimal("4"))])])
        self.assertContains(r, reverse("quotation_detail", args=[self.c.pk]))
        self.assertEqual(self.client.get(url, {**base, "tab": "rows"}).context["tab"], "customers")    # tautan lama tetap jalan
        # tanggal terbalik ditukar, status ngawur diabaikan
        r = self.client.get(url, {"date_from": "2026-10-31", "date_to": "2026-09-01", "status": "x"})
        self.assertEqual((r.context["date_from"], r.context["date_to"], r.context["status"]),
                         (dt.date(2026, 9, 1), dt.date(2026, 10, 31), ""))
        # bawaan: awal bulan lalu s/d hari ini
        r = self.client.get(url)
        self.assertEqual(r.context["date_from"].day, 1)
        self.assertLessEqual(r.context["date_from"], r.context["date_to"])

    def test_branch_scope_and_role(self):
        self.world()
        jkt = Branch.objects.get(code="JKT")
        Quotation.objects.filter(pk=self.b.pk).update(branch=jkt)
        base = {"date_from": "2026-09-01", "date_to": "2026-10-31"}
        self.client.login(username="sales", password=PASSWORD)           # sales SBY: penawaran JKT tidak terlihat
        r = self.client.get(reverse("offer_recap"), base)
        self.assertNotIn(self.b.number, self.nums(r))
        self.assertEqual(self.client.get(reverse("offer_recap"), {**base, "branch": jkt.pk}).context["n_quotes"], 4)   # kunci cabang
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(reverse("offer_recap"), {**base, "branch": jkt.pk})
        self.assertEqual(self.nums(r), [self.b.number])
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("offer_recap")).status_code, 403)

    def test_excel_has_both_sheets(self):
        self.world()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("offer_recap"), {"date_from": "2026-09-01", "date_to": "2026-10-31", "export": "xlsx"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("rekap-penawaran-20260901-20261031.xlsx", r["Content-Disposition"])
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Per pelanggan", "Per barang", "Rincian"])
        first = wb["Per pelanggan"]
        self.assertEqual([c.value for c in first[6]][:8],
                         ["Pelanggan", "Type", "Satuan", "Ditawarkan", "Disetujui", "Belum", "Ditolak", "No. penawaran"])
        self.assertEqual([c.value for c in first[7]][:9],
                         ["PT Halmar Indonesia", "luar-1", "PC", 7, 0, 0, 7, self.c.number, None])
        self.assertEqual([c.value for c in first[8]][:9],
                         ["PT Halmar Indonesia", "PLC-1", "PC", 7, 0, 3, 4, f"{self.b.number}, {self.c.number}", 10])
        ws = wb["Per barang"]
        self.assertEqual([c.value for c in ws[6]][:8],
                         ["Type", "Satuan", "Ditawarkan", "Disetujui", "Belum", "Ditolak", "Jml penawaran", "Stok sekarang"])
        self.assertEqual([c.value for c in ws[7]][:8], ["PLC-1", "PC", 16, 2, 10, 4, 5, 10])
        rows = list(wb["Rincian"].iter_rows(min_row=7, values_only=True))
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0][1:], (self.a.number, "PT Kayu Lestari", "PLC-1", 2, "PC", "Disetujui"))
