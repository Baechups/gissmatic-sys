"""Hapus massal Transaksi Penjualan (hanya draft) & Invoice (belum ada pembayaran): Owner, Admin, Super sales."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from core.models import AuditLog, Branch
from core.tests_base import PASSWORD, Fixtures
from invoicing import services as inv_services
from invoicing.models import Invoice

from .models import Payment, Sale


class BulkDeleteTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.jkt = Branch.objects.get(code="JKT")
        cls.super_sby = User.objects.create_user(username="supersby", password=PASSWORD, branch=cls.sby, super_sales=True)
        cls.super_sby.groups.add(Group.objects.get(name="sales"))

    def sale(self, no, status=Sale.DRAFT, branch=None, paid="0"):
        return Sale.objects.create(number=no, date="2026-10-01", customer=self.customer, warehouse=self.gsby,
                                   branch=branch or self.sby, status=status, customer_name=self.customer.name,
                                   total=Decimal("1000"), amount_paid=Decimal(paid))

    def post(self, user, name, ids):
        self.client.force_login(user)
        return self.client.post(reverse(name), {"ids": ids, "next": "/"})

    def test_sales_deletes_drafts_and_cancelled_own_branch(self):
        """v1.10.13: Sales boleh menghapus draft & penjualan yang dibatalkan di cabangnya (bukan yang terkonfirmasi)."""
        d1, d2 = self.sale("D-1"), self.sale("D-2")
        conf, canc = self.sale("C-1", Sale.CONFIRMED), self.sale("X-1", Sale.CANCELLED)
        d_jkt = self.sale("D-JKT", branch=self.jkt)
        self.client.force_login(self.users["sales"])
        r = self.client.get(reverse("sale_list"))
        self.assertContains(r, f'value="{d1.pk}" form="sdel"')
        self.assertContains(r, f'value="{canc.pk}" form="sdel"')
        self.assertNotContains(r, f'value="{conf.pk}" form="sdel"')
        self.assertEqual(self.client.post(reverse("sale_delete", args=[d_jkt.pk])).status_code, 403)   # cabang lain
        self.post(self.users["sales"], "sale_bulk_delete", [d1.pk, d2.pk, conf.pk, canc.pk, d_jkt.pk])
        self.assertEqual(set(Sale.objects.values_list("number", flat=True)), {"C-1", "D-JKT"})
        self.assertEqual(AuditLog.objects.filter(action="penjualan.draft_hapus").count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="penjualan.batal_hapus").count(), 1)
        # Gudang tetap tidak bisa
        self.assertEqual(self.post(self.users["gudang"], "sale_bulk_delete", [conf.pk]).status_code, 403)
        # Admin: semua cabang
        self.post(self.users["admin"], "sale_bulk_delete", [d_jkt.pk])
        self.assertFalse(Sale.objects.filter(pk=d_jkt.pk).exists())

    def test_invoices_without_payment(self):
        s1, s2 = self.sale("S-1", Sale.CONFIRMED), self.sale("S-2", Sale.CONFIRMED, paid="400")
        Payment.objects.create(sale=s2, date="2026-10-02", amount=Decimal("400"), created_by=self.users["admin"])
        s3 = self.sale("S-3", Sale.CONFIRMED, branch=self.jkt)
        i1, i2, i3 = (inv_services.create_invoice(s.pk, self.users["admin"], dt.date(2026, 10, 5))[0] for s in (s1, s2, s3))
        self.assertEqual(self.post(self.users["sales"], "invoice_bulk_delete", [i1.pk]).status_code, 403)
        self.client.force_login(self.super_sby)
        r = self.client.get(reverse("invoice_list"))
        self.assertContains(r, f'value="{i1.pk}" form="idel"')
        self.assertNotContains(r, f'value="{i2.pk}" form="idel"')   # sudah ada pembayaran
        self.post(self.super_sby, "invoice_bulk_delete", [i1.pk, i2.pk, i3.pk])
        self.assertEqual(set(Invoice.objects.values_list("pk", flat=True)), {i2.pk, i3.pk})
        # invoice baru untuk penjualan yang sama → nomor baru, tidak memakai ulang nomor lama
        new = inv_services.create_invoice(s1.pk, self.users["admin"], dt.date(2026, 10, 6))[0]
        self.assertNotIn(new.number, {i1.number, i2.number, i3.number})
        self.assertEqual(AuditLog.objects.filter(action="invoice.hapus").count(), 1)

    def test_admin_deletes_cancelled_sale_keeps_stock_history(self):
        from django.utils import timezone

        from delivery import services as dsv
        from delivery.models import Delivery, SerialNumber
        from inventory.models import StockLevel, StockMovement

        from . import services as ssv
        s, _ = ssv.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                   "warehouse": self.gsby, "customer_po": "", "notes": ""},
                              [{"product": self.product, "qty": Decimal("2"), "unit_price": Decimal("1000"),
                                "discount_percent": Decimal("0")}])
        ssv.confirm_sale(s.pk, self.users["sales"])
        inv_services.create_invoice(s.pk, self.users["admin"], timezone.localdate())    # sebelum SJ = semua barang
        d, _ = dsv.create_delivery(self.users["gudang"], s.pk, {"date": timezone.localdate()},
                                   [{"sale_line": s.lines.get(), "qty": 2, "serial_numbers": "SN1\nSN2"}])
        p, _ = ssv.add_payment(s.pk, self.users["admin"], timezone.localdate(), Decimal("500"), Payment.TRANSFER)
        ssv.void_payment(p.pk, self.users["admin"], "salah input")
        dsv.void_delivery(d.pk, self.users["gudang"], "batal kirim")
        ssv.cancel_sale(s.pk, self.users["admin"], "customer batal")
        stock = StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty
        n_moves = StockMovement.objects.count()

        # Gudang tidak boleh menghapus yang dibatalkan; Admin (dan Sales cabangnya, v1.10.13) boleh
        self.assertEqual(self.post(self.users["gudang"], "sale_bulk_delete", [s.pk]).status_code, 403)
        self.assertTrue(Sale.objects.filter(pk=s.pk).exists())
        self.client.force_login(self.users["admin"])
        self.assertContains(self.client.get(reverse("sale_list")), f'value="{s.pk}" form="sdel"')
        self.post(self.users["admin"], "sale_bulk_delete", [s.pk])
        self.assertFalse(Sale.objects.filter(pk=s.pk).exists())
        self.assertFalse(Delivery.objects.filter(pk=d.pk).exists())
        self.assertFalse(SerialNumber.objects.filter(serial="SN1").exists())
        self.assertFalse(Payment.objects.filter(pk=p.pk).exists())
        self.assertFalse(Invoice.objects.exists())
        # stok & riwayat pergerakan stok tidak berubah
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, stock)
        self.assertEqual(StockMovement.objects.count(), n_moves)
        self.assertEqual(AuditLog.objects.filter(action="penjualan.batal_hapus").count(), 1)

    def test_sales_cancels_own_branch_only(self):
        """v1.10.13: Sales boleh membatalkan penjualan terkonfirmasi di cabangnya; cabang lain ditolak."""
        from django.utils import timezone

        from . import services as ssv
        s, _ = ssv.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                   "warehouse": self.gsby, "customer_po": "", "notes": ""},
                              [{"product": self.product, "qty": Decimal("1"), "unit_price": Decimal("1000"),
                                "discount_percent": Decimal("0")}])
        ssv.confirm_sale(s.pk, self.users["sales"])
        jkt = self.sale("C-JKT", Sale.CONFIRMED, branch=self.jkt)
        self.client.force_login(self.users["sales"])
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), reverse("sale_cancel", args=[s.pk]))
        self.assertEqual(self.client.post(reverse("sale_cancel", args=[jkt.pk]), {"reason": "uji cabang lain"}).status_code, 403)
        self.client.post(reverse("sale_cancel", args=[s.pk]), {"reason": "customer batal PO"})
        s.refresh_from_db(); jkt.refresh_from_db()
        self.assertEqual((s.status, jkt.status), (Sale.CANCELLED, Sale.CONFIRMED))
