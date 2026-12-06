"""v1.9.89: sheet Pengurangan di export stok, Tgl PO, penjualan jasa (Berita Acara tanpa SJ), Gudang buat invoice."""
import io
import uuid
from decimal import Decimal

from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from core.exceptions import BusinessError
from core.tests_base import PASSWORD
from inventory.models import Product

from . import services
from .models import Sale
from .tests import SaleMixin


class V1989Tests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_stock_export_has_outflow_sheet_per_customer(self):
        s = self.make_sale(qty="2")
        Sale.objects.filter(pk=s.pk).update(customer_po="PO-77", customer_po_date=timezone.localdate())
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("product_list"), {"export": "xlsx"})
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Stok", "Pengurangan"])
        ws = wb["Pengurangan"]
        row = [c.value for c in ws[2]]
        self.assertEqual(row[1], self.product.sku)
        self.assertEqual(row[4], s.customer_name)
        self.assertEqual((row[5], row[6], row[8], row[9]), (s.number, "PO-77", -2, "Belum SJ"))
        self.deliver(s, "1")
        r = self.client.get(reverse("product_list"), {"export": "xlsx"})
        self.assertEqual(load_workbook(io.BytesIO(r.content))["Pengurangan"]["J2"].value, "Sebagian SJ")

    def test_po_date_saved_editable_and_exported(self):
        self.client.login(username="sales", password=PASSWORD)
        s = self.make_sale()
        services.confirm_sale(s.pk, self.users["sales"])
        r = self.client.post(reverse("sale_po_info", args=[s.pk]), {"customer_po": "PO-1", "customer_po_date": "2026-10-20"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual((s.customer_po, str(s.customer_po_date)), ("PO-1", "2026-10-20"))
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "20-10-2026")
        r = self.client.get(reverse("sale_export"), {"period": "month"})
        ws = load_workbook(io.BytesIO(r.content))["Rincian barang"]
        hdr = [c.value for c in ws[5]]
        self.assertEqual(hdr[:5], ["Tanggal", "No. penjualan", "Pelanggan", "No. PO", "Tgl PO"])
        self.assertEqual(ws.cell(row=6, column=5).value.date().isoformat(), "2026-10-20")

    def test_service_sale_uses_berita_acara_not_delivery(self):
        jasa = Product.objects.create(sku="JASA-PROG", name="Jasa program PLC", unit="ls", track_stock=False,
                                      sell_price=Decimal("5000000"))
        s = self.make_sale(qty="1", product=jasa)
        self.assertTrue(s.service_only)                     # semua baris non-stok → otomatis jasa
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="gudang", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("delivery_list")), s.number)
        d = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(d, "Berita Acara (PDF)")
        self.assertNotContains(d, "Buat surat jalan")
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertRedirects(r, reverse("sale_detail", args=[s.pk]), fetch_redirect_response=False)
        # nomor BA bisa diisi; isi dokumen
        services.set_service(s.pk, self.users["sales"], True, "BA/001/X/26", None)
        s.refresh_from_db()
        html = render_to_string("sales/berita_acara.html", {"sale": s, "lines": s.lines.all(), "co": None,
                                                           "ba_number": s.ba_number, "ba_date": timezone.localdate(),
                                                           "signer": self.users["sales"]})
        self.assertIn("BERITA ACARA SERAH TERIMA PEKERJAAN", html)
        self.assertIn("BA/001/X/26", html)
        self.assertIn("Jasa program PLC", html)
        # invoice tetap bisa tanpa SJ
        self.assertEqual(self.client.get(reverse("invoice_create", args=[s.pk])).status_code, 200)
        # matikan mode jasa → kembali ke surat jalan
        services.set_service(s.pk, self.users["sales"], False)
        s.refresh_from_db()
        self.assertFalse(s.service_only)
        self.assertContains(self.client.get(reverse("delivery_list")), s.number)

    def test_service_mode_blocked_when_delivery_exists(self):
        s = self.make_sale(qty="2")
        self.assertFalse(s.service_only)
        services.confirm_sale(s.pk, self.users["sales"])
        self.deliver(s, "1")
        with self.assertRaises(BusinessError):
            services.set_service(s.pk, self.users["sales"], True)

    def test_gudang_can_create_invoice(self):
        s = self.make_sale()
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "Buat invoice")
        r = self.client.get(reverse("invoice_create", args=[s.pk]))
        self.assertEqual(r.status_code, 200)
        form = r.context["form"]
        data = {k: ("" if v is None else v) for k, v in form.initial.items()}
        data.update({"number": "INV-GD-1", "invoice_date": timezone.localdate().isoformat(),
                     "due_date": timezone.localdate().isoformat(), "terms_days": "0", "tax_enabled": "",
                     "use_signature": "", "use_stamp": "", "token": str(uuid.uuid4())})
        r = self.client.post(reverse("invoice_create", args=[s.pk]), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        self.assertEqual(s.invoice.number, "INV-GD-1")
        # v1.9.90: gudang bisa catat pembayaran, tetap tidak bisa buat penjualan
        self.assertEqual(self.client.get(reverse("payment_add", args=[s.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("sale_create")).status_code, 403)

    def test_gudang_can_record_payment(self):
        s = self.make_sale()
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "Catat pembayaran")
        r = self.client.post(reverse("payment_add", args=[s.pk]), {
            "date": timezone.localdate().isoformat(), "amount": "1000", "method": "transfer",
            "reference": "", "notes": "", "token": str(uuid.uuid4())})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual(s.amount_paid, Decimal("1000"))
        self.assertEqual(s.payments.get().created_by, self.users["gudang"])
