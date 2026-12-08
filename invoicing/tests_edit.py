"""Ubah invoice (v1.10.42): nomor, tanggal, jatuh tempo, GST, rekening & catatan; barang/stok tidak berubah."""
import datetime as dt
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog, Branch
from core.tests_base import PASSWORD
from inventory.models import StockLevel, StockMovement
from sales import services as sales_services
from sales.models import Payment, Sale, SaleTerm
from sales.tests import SaleMixin

from .models import Invoice
from .services import create_invoice, update_invoice
from core.exceptions import BusinessError


class InvoiceEditTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        jkt = Branch.objects.get(code="JKT")
        for name, role, branch in (("finance", "finance", cls.sby), ("sales_jkt", "sales", jkt)):
            u = User.objects.create_user(username=name, password=PASSWORD, full_name=name, branch=branch)
            u.groups.add(Group.objects.get(name=role))
            cls.users[name] = u

    def invoice(self, number, qty="1"):
        s = self.make_sale(qty=qty, disc="0", date=dt.date(2026, 10, 1))
        sales_services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), terms_days=30, number=number,
                                bank_info="BCA 1", payment_notes="Transfer", use_signature=True)
        return inv

    def data(self, inv, **kw):
        d = {"number": inv.number, "invoice_date": "2026-10-05", "terms_days": "30", "due_date": "2026-11-04",
             "tax_enabled": "", "tax_rate": "", "bank_info": "BCA 1", "payment_notes": "Transfer", "notes": ""}
        d.update(kw)
        return d

    def post(self, inv, **kw):
        return self.client.post(reverse("invoice_edit", args=[inv.pk]), self.data(inv, **kw))

    def login(self, name="sales"):
        self.client.logout()
        self.assertTrue(self.client.login(username=name, password=PASSWORD))

    # --- hak akses & cabang ---------------------------------------------------------------------------------------
    def test_roles_and_branch(self):
        inv = self.invoice("INV/A/1")
        url, page = reverse("invoice_edit", args=[inv.pk]), reverse("invoice_detail", args=[inv.pk])
        for name in ("owner", "admin", "finance", "sales", "gudang"):
            self.login(name)
            self.assertContains(self.client.get(page), url, msg_prefix=name)
            self.assertEqual(self.client.get(url).status_code, 200, name)
        self.login("karyawan")
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, self.data(inv, number="X")).status_code, 403)
        self.login("sales_jkt")                                                       # cabang lain
        self.assertIn(self.client.get(url).status_code, (403, 404))
        self.assertIn(self.client.post(url, self.data(inv, number="X")).status_code, (403, 404))
        self.assertEqual(Invoice.objects.get(pk=inv.pk).number, "INV/A/1")
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)                       # belum login → halaman masuk

    # --- nomor -----------------------------------------------------------------------------------------------------
    def test_number_rules(self):
        a, b = self.invoice("INV/A/1"), self.invoice("INV/A/2")
        self.login()
        self.assertContains(self.post(b, number="inv/a/1"), "sudah dipakai")         # dobel, beda huruf
        term = SaleTerm.objects.create(sale=a.sale, label="DP", percent=D("30"), number="INV/T/9")
        self.assertContains(self.post(b, number="inv/t/9"), "sudah dipakai")         # dobel dengan invoice termin
        with self.assertRaises(BusinessError):                                         # buat invoice baru juga dicek
            s = self.make_sale(qty="1", disc="0", date=dt.date(2026, 10, 1))
            sales_services.confirm_sale(s.pk, self.users["sales"])
            create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5), number="INV/T/9")
        term.delete()
        self.assertEqual(self.post(b, number="").status_code, 200)                    # wajib
        self.assertEqual(self.post(b, number="X" * 31).status_code, 200)              # maks 30
        self.post(b, number="  INV/A/2   baru ")                                       # spasi dirapikan
        self.assertEqual(Invoice.objects.get(pk=b.pk).number, "INV/A/2 baru")
        b.refresh_from_db()
        self.post(b, number="inv/a/2 BARU")                                            # nomor sendiri, beda huruf
        self.assertEqual(Invoice.objects.get(pk=b.pk).number, "inv/a/2 BARU")
        self.post(a, number="INV/A/2")                                                 # nomor lama b sudah bebas
        self.assertEqual(Invoice.objects.get(pk=a.pk).number, "INV/A/2")

    # --- tanggal ---------------------------------------------------------------------------------------------------
    def test_dates(self):
        inv = self.invoice("INV/A/1")
        self.login()
        self.assertContains(self.post(inv, invoice_date="2026-09-30", due_date="2026-10-30"), "sebelum tanggal penjualan")
        r = self.post(inv, invoice_date="2026-10-10", due_date="2026-10-09")
        self.assertContains(r, "Jatuh tempo tidak boleh sebelum tanggal invoice")
        self.assertEqual(self.client.get(reverse("invoice_edit", args=[inv.pk])).context["form"]["terms_days"].value(), 30)
        self.post(inv, invoice_date="2026-10-01", terms_days="0", due_date="2026-10-01")   # sama dgn tgl penjualan, tunai
        inv.refresh_from_db()
        self.assertEqual((inv.invoice_date, inv.due_date), (dt.date(2026, 10, 1), dt.date(2026, 10, 1)))
        # jatuh tempo lewat → muncul di filter "lewat jatuh tempo" daftar invoice
        self.assertContains(self.client.get(reverse("invoice_list"), {"status": "overdue"}), "INV/A/1")

    # --- GST & pembayaran ------------------------------------------------------------------------------------------
    def test_tax_and_payments(self):
        inv = self.invoice("INV/A/1")
        s = inv.sale
        base = s.total
        sales_services.add_payment(s.pk, self.users["finance"], dt.date(2026, 10, 6), base, Payment.TRANSFER)
        s.refresh_from_db()
        self.assertEqual(s.payment_status, Sale.PAID)
        self.login("finance")
        self.post(inv, tax_enabled="on", tax_rate="11")                                 # GST naik → belum lunas lagi
        s.refresh_from_db()
        self.assertEqual((s.tax_enabled, s.tax_rate, s.total), (True, D("11"), base + s.tax_amount))
        self.assertEqual(s.payment_status, Sale.PARTIAL)
        self.post(inv, tax_enabled="on", tax_rate="12")                                 # ganti tarif
        s.refresh_from_db()
        self.assertEqual(s.tax_rate, D("12"))
        sales_services.add_payment(s.pk, self.users["finance"], dt.date(2026, 10, 7), s.balance_due, Payment.TRANSFER)
        r = self.post(inv, number="INV/A/BARU", tax_enabled="", tax_rate="")           # GST dihapus < dibayar → ditolak
        self.assertContains(r, "lebih kecil dari pembayaran")
        s.refresh_from_db()
        inv.refresh_from_db()
        self.assertEqual((s.tax_enabled, inv.number), (True, "INV/A/1"))               # tidak ada yang tersimpan
        self.assertContains(self.post(inv, tax_enabled="on", tax_rate=""), "Isi tarif GST")

    # --- isi lain, tanda tangan, audit, stok -----------------------------------------------------------------------
    def test_snapshot_audit_and_stock_untouched(self):
        inv = self.invoice("INV/A/1", qty="2")
        snap0 = dict(inv.company_snapshot)
        level0 = StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty
        moves0 = StockMovement.objects.count()
        lines0 = list(inv.sale.lines.values_list("qty", "unit_price", "line_total"))
        self.login("gudang")                                                           # orang lain yang mengubah
        r = self.post(inv)                                                             # tanpa perubahan
        self.assertFalse(AuditLog.objects.filter(action="invoice.ubah").exists())
        self.assertContains(self.client.get(r["Location"]), "Tidak ada yang berubah")
        self.post(inv, bank_info="Mandiri 9", payment_notes="", notes="<b>catatan</b>")
        inv.refresh_from_db()
        snap = inv.company_snapshot
        self.assertEqual((snap["bank_info"], snap["payment_notes"], inv.notes), ("Mandiri 9", "", "<b>catatan</b>"))
        for k in ("signer_name", "signer_title", "signature", "name", "address", "gst_reg_no"):
            self.assertEqual(snap.get(k), snap0.get(k), k)                             # penanda tangan & kop tetap
        self.assertEqual(snap["signer_name"], "Sales")
        page = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(page, "Mandiri 9")
        self.assertContains(page, "&lt;b&gt;catatan&lt;/b&gt;")                        # tidak jadi HTML
        log = AuditLog.objects.get(action="invoice.ubah")
        self.assertEqual(sorted(log.data["diubah"]), ["catatan", "catatan_bayar", "rekening"])
        self.assertEqual(log.user, self.users["gudang"])
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, level0)
        self.assertEqual(StockMovement.objects.count(), moves0)
        self.assertEqual(list(inv.sale.lines.values_list("qty", "unit_price", "line_total")), lines0)

    def test_save_terms_to_customer(self):
        inv = self.invoice("INV/A/1")
        self.login("admin")
        self.post(inv, terms_days="45", due_date="2026-11-19", save_terms="on")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.payment_terms_days, 45)
        self.assertEqual(Invoice.objects.get(pk=inv.pk).due_date, dt.date(2026, 11, 19))

    # --- tampil di tempat lain -------------------------------------------------------------------------------------
    def test_new_number_everywhere(self):
        inv = self.invoice("INV/A/1")
        self.login("admin")
        self.post(inv, number="INV/SBY/0999/X/26")
        self.assertContains(self.client.get(reverse("invoice_list"), {"q": "0999"}), "INV/SBY/0999/X/26")
        self.assertContains(self.client.get(reverse("sale_detail", args=[inv.sale_id])), "INV/SBY/0999/X/26")
        r = self.client.get(reverse("invoice_xlsx", args=[inv.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn("INV-SBY-0999-X-26", r["Content-Disposition"])
        from openpyxl import load_workbook
        import io
        wb = load_workbook(io.BytesIO(r.content))
        self.assertIn("INV/SBY/0999/X/26", [c.value for ws in wb for row in ws.iter_rows() for c in row])
        self.assertTrue(update_invoice(inv.pk, self.users["admin"], "INV/SBY/0999/X/26", dt.date(2026, 10, 5),
                                       dt.date(2026, 11, 4), bank_info="BCA 1", payment_notes="Transfer"))

    def test_cancelled_sale_cannot_edit(self):
        inv = self.invoice("INV/A/9")
        Sale.objects.filter(pk=inv.sale_id).update(status=Sale.CANCELLED)
        self.login("admin")
        self.assertNotContains(self.client.get(reverse("invoice_detail", args=[inv.pk])), "/ubah/")
        self.assertRedirects(self.client.get(reverse("invoice_edit", args=[inv.pk])),
                             reverse("invoice_detail", args=[inv.pk]), fetch_redirect_response=False)
        self.post(inv, number="INV/A/10")
        self.assertEqual(Invoice.objects.get(pk=inv.pk).number, "INV/A/9")
        with self.assertRaises(BusinessError):
            update_invoice(inv.pk, self.users["admin"], "INV/A/10", dt.date(2026, 10, 5), dt.date(2026, 11, 4))

    def test_invoice_date_back_to_po_date(self):
        """v1.10.84: PO 12 Okt baru diinput 16 Okt -> invoice boleh bertanggal 12 Okt (Tgl PO), tidak lebih awal."""
        s = self.make_sale(qty="1", disc="0", date=dt.date(2026, 10, 16))
        sales_services.confirm_sale(s.pk, self.users["sales"])
        self.login("sales")
        url = reverse("invoice_create", args=[s.pk])
        r = self.client.get(url)
        self.assertContains(r, 'min="2026-10-16"')                      # tanpa Tgl PO: aturan lama
        self.assertNotContains(r, "PO yang telat diinput")
        with self.assertRaisesMessage(BusinessError, "sebelum tanggal penjualan"):
            create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 15), terms_days=30, number="INV/PO/1")
        Sale.objects.filter(pk=s.pk).update(customer_po_date=dt.date(2026, 10, 12))
        r = self.client.get(url)
        self.assertContains(r, 'min="2026-10-12"')
        self.assertContains(r, "Tgl PO 12 Oktober 2026")
        with self.assertRaisesMessage(BusinessError, "sebelum Tgl PO (12-10-2026)"):
            create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 11), terms_days=30, number="INV/PO/1")
        r = self.client.post(url, {"number": "INV/PO/1", "invoice_date": "2026-10-12", "terms_days": "30",
                                   "due_date": "2026-11-11", "tax_enabled": "", "tax_rate": "", "bank_info": "BCA 1",
                                   "payment_notes": "Transfer", "notes": ""})
        inv = Invoice.objects.get(sale=s)
        self.assertRedirects(r, reverse("invoice_detail", args=[inv.pk]), fetch_redirect_response=False)
        self.assertEqual(inv.invoice_date, dt.date(2026, 10, 12))
        # ubah invoice: aturan sama
        with self.assertRaisesMessage(BusinessError, "sebelum Tgl PO"):
            update_invoice(inv.pk, self.users["sales"], inv.number, dt.date(2026, 10, 11), dt.date(2026, 11, 11))
        self.assertContains(self.client.get(reverse("invoice_edit", args=[inv.pk])), 'min="2026-10-12"')
        # Tgl PO sesudah tanggal penjualan tidak memundurkan batas
        Sale.objects.filter(pk=s.pk).update(customer_po_date=dt.date(2026, 10, 20))
        with self.assertRaisesMessage(BusinessError, "sebelum tanggal penjualan"):
            update_invoice(inv.pk, self.users["sales"], inv.number, dt.date(2026, 10, 12), dt.date(2026, 11, 11))
