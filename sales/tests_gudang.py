"""v1.9.87: role Gudang bisa melihat menu Penjualan (lihat saja), tidak bisa membuat penawaran / transaksi penjualan."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD
from invoicing.services import create_invoice
from quotations import services as qsv
from quotations import tests as qt

from . import services
from .tests import SaleMixin


class GudangViewOnlyTests(SaleMixin, TestCase):
    header = qt.QuotationTests.header
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_gudang_sees_sales_menu_but_cannot_create(self):
        q, _ = qsv.save_quotation(self.users["sales"], self.header(), [self.line()])
        s = self.make_sale()
        services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["admin"], timezone.localdate(), number="INV-G1")
        self.client.login(username="gudang", password=PASSWORD)
        home = self.client.get(reverse("dashboard"))
        for label in ("Penawaran", "Transaksi Penjualan", "Invoice", "Pelanggan"):
            self.assertContains(home, label)
        # lihat: 200
        for name, args in [("quotation_list", []), ("quotation_detail", [q.pk]), ("project_list", []), ("sale_list", []),
                           ("sale_detail", [s.pk]), ("invoice_list", []), ("invoice_detail", [inv.pk]), ("payment_list", []),
                           ("customer_list", []), ("customer_detail", [self.customer.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)
        # tidak ada tombol buat/ubah
        self.assertNotContains(self.client.get(reverse("quotation_list")), "+ Penawaran baru")
        self.assertNotContains(self.client.get(reverse("sale_list")), "+ Penjualan baru")
        d = self.client.get(reverse("quotation_detail", args=[q.pk]))
        self.assertNotContains(d, "Jadikan penjualan")
        self.assertNotContains(d, "Revisi (R")
        d = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(d, "Catat pembayaran")                 # v1.9.90: gudang boleh catat pembayaran
        self.assertNotContains(d, "Salin ke draft baru")
        self.assertContains(d, "Buat surat jalan")                 # gudang tetap bisa buat SJ
        # buat/ubah ditolak di server
        for name, args in [("quotation_create", []), ("project_create", []), ("sale_create", []),
                           ("quotation_form", [q.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403, name)
        self.assertEqual(self.client.post(reverse("quotation_convert", args=[q.pk]), {"warehouse": self.gsby.pk}).status_code, 403)
        self.assertEqual(self.client.post(reverse("sale_copy", args=[s.pk])).status_code, 403)
        # karyawan tetap tidak punya akses
        self.client.login(username="karyawan", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("sale_list")).status_code, 403)
