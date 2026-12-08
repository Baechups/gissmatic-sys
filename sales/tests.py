import io
import datetime as dt
import threading
import uuid
from decimal import Decimal

from django.db import connection
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.models import CompanySetting
from core.tests_base import PASSWORD, Fixtures
from inventory.models import Product, StockLevel, StockMovement
from invoicing.models import Invoice
from invoicing.services import create_invoice

from . import services
from .models import Sale, SalePOFile
from .reports import build_report


def level(p, wh):
    return StockLevel.objects.get(product=p, warehouse=wh).qty


class SaleMixin(Fixtures):
    def make_sale(self, qty="3", price=None, disc="0", tax=False, product=None, user=None, key=None, date=None):
        p = product or self.product
        header = {"date": date or timezone.localdate(), "customer": self.customer, "warehouse": self.gsby,
                  "tax_enabled": tax, "customer_po": "", "notes": ""}
        lines = [{"product": p, "qty": Decimal(qty), "unit_price": Decimal(price or p.sell_price),
                  "discount_percent": Decimal(disc)}]
        sale, _ = services.save_draft(user or self.users["sales"], header, lines, idempotency_key=key)
        return sale

    def deliver(self, sale, qty=None, user=None, sn=""):
        from delivery.services import create_delivery
        lines = [{"sale_line": l, "qty": Decimal(qty) if qty else l.qty, "serial_numbers": sn} for l in sale.lines.all()]
        return create_delivery(user or self.users["gudang"], sale.pk, {"date": timezone.localdate()}, lines)[0]


class SaleFlowTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_draft_does_not_touch_stock(self):
        s = self.make_sale()
        self.assertEqual(s.status, Sale.DRAFT)
        self.assertTrue(s.number.startswith(("SO-", "POGIS")))    # otomatis: POGIS{cabang}-{urut}-{mm}-{yy}-{kode}
        self.assertEqual(level(self.product, self.gsby), 10)
        r = build_report(timezone.localdate(), timezone.localdate())
        self.assertEqual(r["total_sales"], 0)

    def test_confirm_reduces_stock_delivery_does_not(self):
        s = self.make_sale(qty="3")
        services.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(level(self.product, self.gsby), 7)    # v1.9.88: stok berkurang saat konfirmasi (dapat PO)
        _, changed = services.confirm_sale(s.pk, self.users["sales"])
        self.assertFalse(changed)
        self.assertEqual(level(self.product, self.gsby), 7)    # konfirmasi ulang tidak memotong lagi
        self.deliver(s, "2")
        self.assertEqual(level(self.product, self.gsby), 7)    # surat jalan tidak memotong stok lagi
        self.deliver(s, "1")
        self.assertEqual(level(self.product, self.gsby), 7)
        with self.assertRaises(BusinessError):   # sisa 0
            self.deliver(s, "1")
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 1)
        self.assertEqual(StockMovement.objects.filter(movement_type="delivery").count(), 0)

    def test_indent_order_delivery_limited_to_available_stock(self):
        s = self.make_sale(qty="11")
        services.confirm_sale(s.pk, self.users["sales"])   # v1.10.40: barang indent tidak mengurangi stok (tak minus)
        self.assertEqual(level(self.product, self.gsby), 10)
        with self.assertRaises(BusinessError):             # v1.10.34: SJ tidak bisa melebihi stok tersedia (10)
            self.deliver(s)
        self.deliver(s, qty="10")                          # kirim yang tersedia → stok berkurang saat SJ; 1 menunggu
        self.assertEqual(level(self.product, self.gsby), 0)

    def test_confirmed_cannot_be_edited_or_deleted(self):
        s = self.make_sale()
        services.confirm_sale(s.pk, self.users["sales"])
        with self.assertRaises(BusinessError):
            services.save_draft(self.users["sales"], {"date": s.date, "customer": self.customer, "warehouse": self.gsby},
                                [{"product": self.product, "qty": 1, "unit_price": 1, "discount_percent": 0}], sale=s)
        with self.assertRaises(BusinessError):
            services.delete_draft(s.pk, self.users["sales"])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertEqual(r.status_code, 302)

    def test_cancel_requires_void_delivery_and_reverses_once(self):
        from delivery.services import void_delivery
        s = self.make_sale(qty="4")
        services.confirm_sale(s.pk, self.users["sales"])
        d = self.deliver(s)
        self.assertEqual(level(self.product, self.gsby), 6)    # dipotong saat konfirmasi
        with self.assertRaises(BusinessError):
            services.cancel_sale(s.pk, self.users["admin"], "")
        with self.assertRaises(BusinessError):   # surat jalan masih aktif
            services.cancel_sale(s.pk, self.users["admin"], "Pelanggan membatalkan PO")
        void_delivery(d.pk, self.users["gudang"], "Barang dikembalikan customer")
        void_delivery(d.pk, self.users["gudang"], "Barang dikembalikan customer")   # idempoten
        self.assertEqual(level(self.product, self.gsby), 6)    # pesanan masih aktif → stok tetap terpotong
        services.cancel_sale(s.pk, self.users["admin"], "Pelanggan membatalkan PO")
        _, changed = services.cancel_sale(s.pk, self.users["admin"], "Pelanggan membatalkan PO")
        self.assertFalse(changed)
        self.assertEqual(level(self.product, self.gsby), 10)   # batal penjualan → stok kembali sekali
        self.assertEqual(StockMovement.objects.filter(movement_type="sale_cancel").count(), 1)
        s.refresh_from_db()
        self.assertEqual(s.status, Sale.CANCELLED)
        self.assertEqual(s.cancel_reason, "Pelanggan membatalkan PO")
        with self.assertRaises(BusinessError):
            services.confirm_sale(s.pk, self.users["sales"])
        r = build_report(timezone.localdate(), timezone.localdate())
        self.assertEqual(r["total_sales"], 0)

    def test_cancel_blocked_with_active_payment(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        p, _ = services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("100000"), "transfer")
        with self.assertRaises(BusinessError):
            services.cancel_sale(s.pk, self.users["admin"], "Batal karena salah input")
        services.void_payment(p.pk, self.users["admin"], "Dana dikembalikan")
        services.cancel_sale(s.pk, self.users["admin"], "Batal karena salah input")

    def test_partial_payments(self):
        s = self.make_sale(qty="2")  # 2.000.000
        services.confirm_sale(s.pk, self.users["sales"])
        services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("500000"), "transfer", "TRX1")
        s.refresh_from_db()
        self.assertEqual(s.payment_status, Sale.PARTIAL)
        self.assertEqual(s.balance_due, Decimal("1500000"))
        with self.assertRaises(BusinessError):
            services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1500001"), "transfer")
        services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1500000"), "cash")
        s.refresh_from_db()
        self.assertEqual(s.payment_status, Sale.PAID)
        self.assertEqual(s.balance_due, 0)

    def test_payment_requires_confirmed(self):
        s = self.make_sale()
        with self.assertRaises(BusinessError):
            services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1"), "cash")

    def test_payment_idempotent(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        key = uuid.uuid4()
        services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1000"), "cash", idempotency_key=key)
        _, created = services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("1000"), "cash", idempotency_key=key)
        self.assertFalse(created)
        s.refresh_from_db()
        self.assertEqual(s.amount_paid, Decimal("1000"))

    def test_draft_idempotent(self):
        key = uuid.uuid4()
        a = self.make_sale(key=key)
        b = self.make_sale(key=key)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(Sale.objects.count(), 1)

    def test_tax_and_discount_snapshot(self):
        co = CompanySetting.get()
        co.tax_rate = Decimal("11")
        co.save()
        s = self.make_sale(qty="2", disc="10", tax=True)
        self.assertEqual(s.subtotal, Decimal("2000000"))
        self.assertEqual(s.discount_total, Decimal("200000"))
        self.assertEqual(s.tax_amount, Decimal("198000"))
        self.assertEqual(s.total, Decimal("1998000"))
        services.confirm_sale(s.pk, self.users["sales"])
        co.tax_rate = Decimal("12")
        co.save()
        s.refresh_from_db()
        self.assertEqual(s.tax_rate, Decimal("11"))

    def test_discount_in_rupiah_per_line(self):
        """v1.10.99: diskon baris bisa diketik rupiah — nilainya pas, persen hanya hasil hitung."""
        self.client.login(username="sales", password=PASSWORD)
        data = {
            "token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
            "warehouse": self.gsby.pk, "customer_po": "PO-D", "notes": "",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.product.sku, "lines-0-qty": "1", "lines-0-unit_price": "4350000",
            "lines-0-discount_percent": "2.3", "lines-0-discount_type": "amt", "lines-0-discount_nominal": "100000",
            "action": "save",
        }
        self.assertEqual(self.client.post(reverse("sale_create"), data).status_code, 302)
        s = Sale.objects.get()
        l = s.lines.get()
        self.assertEqual((s.subtotal, s.discount_total, s.total), (Decimal("4350000"), Decimal("100000"), Decimal("4250000")))
        self.assertEqual((l.discount_fixed, l.discount_amount, l.discount_percent, l.line_total),
                         (True, Decimal("100000"), Decimal("2.30"), Decimal("4250000")))    # 2,3% biasa = 100.050
        # form ubah menampilkan lagi pilihan S$ dan angkanya; detail menampilkan rupiahnya
        page = self.client.get(reverse("sale_form", args=[s.pk]))
        f = page.context["lines"].forms[0]
        self.assertEqual((f.initial["discount_type"], str(f.initial["discount_nominal"])), ("amt", "100000"))
        self.assertContains(page, '<option value="amt" selected>S$</option>', html=True)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), "S$ 100,000.00")
        # qty berubah: diskon rupiah tetap (per baris, bukan per pcs)
        data.update({"lines-0-qty": "2", "token": str(uuid.uuid4())})
        self.assertEqual(self.client.post(reverse("sale_form", args=[s.pk]), data).status_code, 302)
        s.refresh_from_db()
        self.assertEqual((s.subtotal, s.discount_total), (Decimal("8700000"), Decimal("100000")))
        self.assertEqual(s.lines.get().discount_percent, Decimal("1.15"))
        # salinan draft membawa diskon rupiahnya
        new = services.copy_to_draft(s.pk, self.users["sales"])
        self.assertEqual((new.lines.get().discount_fixed, new.discount_total), (True, Decimal("100000")))
        # melebihi nilai baris → ditolak, data tidak berubah
        data.update({"lines-0-discount_nominal": "8700001", "token": str(uuid.uuid4())})
        r = self.client.post(reverse("sale_form", args=[s.pk]), data)
        self.assertContains(r, "diskon S$ melebihi nilai baris")
        s.refresh_from_db()
        self.assertEqual(s.discount_total, Decimal("100000"))
        # kembali ke persen: angka rupiah diabaikan
        data.update({"lines-0-discount_type": "pct", "lines-0-discount_percent": "10", "token": str(uuid.uuid4())})
        self.assertEqual(self.client.post(reverse("sale_form", args=[s.pk]), data).status_code, 302)
        s.refresh_from_db()
        l = s.lines.get()
        self.assertEqual((l.discount_fixed, l.discount_percent, s.discount_total), (False, Decimal("10.00"), Decimal("870000")))
        # layanan langsung: diskon rupiah kecil (0,00%) tetap dipotong; minus ditolak
        s2, _ = services.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                          "warehouse": self.gsby, "tax_enabled": False, "customer_po": "", "notes": ""},
                                    [{"product": self.product, "qty": Decimal("1"), "unit_price": Decimal("10000000"),
                                      "discount_percent": Decimal("0"), "discount_nominal": Decimal("100")}])
        l2 = s2.lines.get()
        self.assertEqual((l2.discount_percent, l2.discount_amount, s2.total), (Decimal("0.00"), Decimal("100"), Decimal("9999900")))
        from delivery.sj_excel import discount_row
        self.assertEqual(discount_row(l2), ("DISCOUNT", Decimal("-100")))   # faktur: harga asli + baris diskon (v1.10.101)
        with self.assertRaises(BusinessError):
            services.save_draft(self.users["sales"], {"date": timezone.localdate(), "customer": self.customer,
                                                      "warehouse": self.gsby, "tax_enabled": False, "customer_po": "", "notes": ""},
                                [{"product": self.product, "qty": Decimal("1"), "unit_price": Decimal("1000"),
                                  "discount_percent": Decimal("0"), "discount_nominal": Decimal("-1")}])

    def test_tax_without_rate_rejected(self):
        CompanySetting.objects.filter(pk=CompanySetting.get().pk).update(tax_rate=Decimal("0"))
        with self.assertRaises(BusinessError):
            self.make_sale(tax=True)

    def test_copy_to_draft(self):
        s = self.make_sale(qty="2")
        services.confirm_sale(s.pk, self.users["sales"])
        new = services.copy_to_draft(s.pk, self.users["sales"])
        self.assertEqual(new.status, Sale.DRAFT)
        self.assertEqual(new.copied_from, s)
        self.assertEqual(new.total, s.total)

    def test_http_create_and_confirm_double_click(self):
        self.client.login(username="sales", password=PASSWORD)
        token = str(uuid.uuid4())
        data = {
            "token": token, "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
            "warehouse": self.gsby.pk, "customer_po": "PO-9", "notes": "",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": self.product.sku, "lines-0-qty": "2", "lines-0-unit_price": "1000000",
            "lines-0-discount_percent": "0", "action": "confirm",
        }
        r1 = self.client.post(reverse("sale_create"), data)
        r2 = self.client.post(reverse("sale_create"), data)
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(Sale.objects.get().status, Sale.CONFIRMED)
        self.assertEqual(level(self.product, self.gsby), 8)     # v1.9.88: dipotong saat konfirmasi
        s = Sale.objects.get()
        self.client.post(reverse("sale_confirm", args=[s.pk]))
        # surat jalan via HTTP, klik ganda → satu dokumen
        self.client.login(username="gudang", password=PASSWORD)
        line = s.lines.get()
        data = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "warehouse": self.gsby.pk,
                "ship_to_name": "PT X", f"qty-{line.pk}": "2", f"sn-{line.pk}": "SN-A1\nSN-A2"}
        r1 = self.client.post(reverse("delivery_create", args=[s.pk]), data)
        r2 = self.client.post(reverse("delivery_create", args=[s.pk]), data)
        self.assertEqual((r1.status_code, r2.status_code), (302, 302))
        self.assertEqual(s.deliveries.count(), 1)
        self.assertEqual(level(self.product, self.gsby), 8)

    def test_http_form_validation_messages(self):
        self.client.login(username="sales", password=PASSWORD)
        data = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": self.product.sku, "lines-0-qty": "0", "lines-0-unit_price": "1000",
                "lines-0-discount_percent": "0", "action": "save"}
        r = self.client.post(reverse("sale_create"), data)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Qty harus lebih dari 0")
        self.assertEqual(Sale.objects.count(), 0)


class InvoiceTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_invoice_from_confirmed_only_and_unique(self):
        s = self.make_sale(qty="1")
        with self.assertRaises(BusinessError):
            create_invoice(s.pk, self.users["sales"], timezone.localdate())
        services.confirm_sale(s.pk, self.users["sales"])
        inv, created = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        self.assertTrue(created)
        self.assertRegex(inv.number, r"^INV-\d{6}-0001$")
        inv2, created2 = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        self.assertFalse(created2)
        self.assertEqual(inv.pk, inv2.pk)
        self.assertEqual(inv.due_date, inv.invoice_date + dt.timedelta(days=30))

    def test_numbering_sequential_per_month(self):
        nums = []
        for _ in range(3):
            s = self.make_sale(qty="1", date=dt.date(2026, 10, 1))
            services.confirm_sale(s.pk, self.users["sales"])
            nums.append(create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 5))[0].number)
        self.assertEqual(nums, ["INV-202610-0001", "INV-202610-0002", "INV-202610-0003"])
        s = self.make_sale(qty="1", date=dt.date(2026, 10, 1))
        services.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(create_invoice(s.pk, self.users["sales"], dt.date(2026, 11, 1))[0].number, "INV-202611-0001")

    def test_invoice_snapshot_immune_to_master_changes(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        Product.objects.filter(pk=self.product.pk).update(name="Nama Baru", sell_price=Decimal("5"))
        self.customer.name = "Nama Pelanggan Baru"
        self.customer.save()
        co = CompanySetting.get()
        co.bank_info = "Rekening Baru"
        co.save()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("invoice_detail", args=[inv.pk]))
        self.assertContains(r, "PLC Uji")
        self.assertContains(r, "PT Pelanggan")
        self.assertNotContains(r, "Nama Baru")
        self.assertNotContains(r, "Rekening Baru")
        self.assertContains(r, "1,000,000")

    def test_print_and_pdf_do_not_change_stock_or_sales(self):
        s = self.make_sale(qty="2")
        services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        before = (level(self.product, self.gsby), StockMovement.objects.count(), Sale.objects.count(), Invoice.objects.count())
        self.client.login(username="sales", password=PASSWORD)
        for _ in range(3):
            self.assertEqual(self.client.get(reverse("invoice_detail", args=[inv.pk])).status_code, 200)
            r = self.client.get(reverse("invoice_xlsx", args=[inv.pk]))
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.content[:2], b"PK")
        after = (level(self.product, self.gsby), StockMovement.objects.count(), Sale.objects.count(), Invoice.objects.count())
        self.assertEqual(before, after)

    def test_status_labels(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        self.assertEqual(inv.status_label, "BELUM DIBAYAR")
        p, _ = services.add_payment(s.pk, self.users["sales"], timezone.localdate(), Decimal("400000"), "transfer")
        inv.refresh_from_db(); inv.sale.refresh_from_db()
        self.assertEqual(Invoice.objects.get(pk=inv.pk).status_label, "SEBAGIAN DIBAYAR")
        services.void_payment(p.pk, self.users["admin"], "Salah catat")
        services.cancel_sale(s.pk, self.users["admin"], "Batal pesanan")
        self.assertEqual(Invoice.objects.get(pk=inv.pk).status_label, "DIBATALKAN")


class ReportTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_report_definitions(self):
        today = timezone.localdate()
        s1 = self.make_sale(qty="2")                                 # 2.000.000
        services.confirm_sale(s1.pk, self.users["sales"])
        services.add_payment(s1.pk, self.users["sales"], today, Decimal("500000"), "transfer")
        s2 = self.make_sale(qty="10", product=self.product2)          # 125.000
        services.confirm_sale(s2.pk, self.users["sales"])
        self.make_sale(qty="1")                                      # draft — tidak dihitung
        s4 = self.make_sale(qty="1")
        services.confirm_sale(s4.pk, self.users["sales"])
        services.cancel_sale(s4.pk, self.users["admin"], "Batal uji")  # tidak dihitung
        r = build_report(today, today)
        self.assertEqual(r["count"], 2)
        self.assertEqual(r["total_sales"], Decimal("2125000"))
        self.assertEqual(r["payments_received"], Decimal("500000"))
        self.assertEqual(r["receivable_period"], Decimal("1625000"))
        self.assertEqual(r["top_products"][0]["product__sku"], "KBL-1")  # qty 10 > 2
        rp = build_report(today, today, product=self.product)
        self.assertEqual(rp["product_qty"], Decimal("2"))
        self.assertEqual(rp["product_amount"], Decimal("2000000"))
        rc = build_report(today, today, customer=self.customer)
        self.assertEqual(rc["total_sales"], Decimal("2125000"))

    def test_report_page_and_exports(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="sales", password=PASSWORD)
        for q in ["", "?preset=today", "?preset=custom&date_from=2026-01-01&date_to=2026-12-31&group=monthly",
                  f"?product={self.product.pk}"]:
            self.assertEqual(self.client.get(reverse("sales_report") + q).status_code, 200)
        for kind in ["transaksi", "barang", "terlaris"]:
            r = self.client.get(reverse("sales_report") + f"?export=csv&kind={kind}")
            self.assertEqual(r.status_code, 200)
            self.assertIn("text/csv", r["Content-Type"])
        r = self.client.get(reverse("sales_report") + "?export=xlsx")
        self.assertEqual(r.content[:2], b"PK")

    def test_dashboard_numbers(self):
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="owner", password=PASSWORD)
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.context["sales_today"], Decimal("1000000"))
        self.assertEqual(r.context["receivable"], Decimal("1000000"))


@skipUnlessDBFeature("has_select_for_update")
class ConcurrencyTests(SaleMixin, TransactionTestCase):
    """Permintaan bersamaan tidak boleh menghasilkan pengurangan stok atau nomor ganda."""

    def setUp(self):
        self.make_world()

    def _parallel(self, fn, n=6):
        errors, results = [], []
        barrier = threading.Barrier(n)

        def run():
            try:
                barrier.wait()
                results.append(fn())
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                connection.close()
        threads = [threading.Thread(target=run) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results, errors

    def test_concurrent_confirm(self):
        s = self.make_sale(qty="3")
        results, errors = self._parallel(lambda: services.confirm_sale(s.pk, self.users["sales"]))
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for _, changed in results if changed), 1)
        self.assertEqual(level(self.product, self.gsby), 7)      # dipotong sekali saja

    def test_concurrent_same_delivery_only_once(self):
        s = self.make_sale(qty="3")
        services.confirm_sale(s.pk, self.users["sales"])
        results, errors = self._parallel(lambda: self.deliver(s))
        self.assertEqual(len(results), 1)
        self.assertTrue(all(isinstance(e, BusinessError) for e in errors))
        self.assertEqual(level(self.product, self.gsby), 7)
        self.assertEqual(StockMovement.objects.filter(movement_type="delivery").count(), 0)   # stok dipotong saat konfirmasi

    def test_concurrent_deliveries_all_recorded(self):
        sales = [self.make_sale(qty="4") for _ in range(5)]  # 20 dibutuhkan, stok 10
        for s in sales:
            services.confirm_sale(s.pk, self.users["sales"])
        it = iter(sales)
        lock = threading.Lock()

        def nxt():
            with lock:
                s = next(it)
            return self.deliver(s)
        results, errors = self._parallel(nxt, n=5)
        # v1.10.34: stok 10 cukup untuk 2 pesanan pertama (urut tanggal); sisanya ditolak (barang belum tersedia),
        # tidak ada kiriman ganda; v1.10.40: 2 pesanan pertama memotong stok saat konfirmasi (10 − 8 = 2), 3 sisanya
        # otomatis jadi indent (stok tidak cukup) — stok tidak minus
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(d.sale_id for d in results), sorted(s.pk for s in sales[:2]))
        self.assertTrue(errors and all(isinstance(e, BusinessError) for e in errors))
        self.assertEqual(level(self.product, self.gsby), 2)
        self.assertEqual([s.lines.get().supply for s in Sale.objects.filter(pk__in=[x.pk for x in sales]).order_by("pk")],
                         ["ready", "ready", "indent", "indent", "indent"])

    def test_concurrent_invoice_numbers_unique(self):
        sales = []
        for _ in range(6):
            s = self.make_sale(qty="1", date=dt.date(2026, 10, 1))
            services.confirm_sale(s.pk, self.users["sales"])
            sales.append(s)
        it = iter(sales)
        lock = threading.Lock()

        def nxt():
            with lock:
                s = next(it)
            return create_invoice(s.pk, self.users["sales"], dt.date(2026, 10, 10))[0].number
        results, errors = self._parallel(nxt)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [f"INV-202610-{i:04d}" for i in range(1, 7)])

    def test_concurrent_void_delivery(self):
        from delivery.services import void_delivery
        s = self.make_sale(qty="5")
        services.confirm_sale(s.pk, self.users["sales"])
        d = self.deliver(s)
        results, errors = self._parallel(lambda: void_delivery(d.pk, self.users["admin"], "Batal bersamaan"))
        self.assertEqual(errors, [])
        self.assertEqual(level(self.product, self.gsby), 5)      # pesanan masih aktif → stok tetap terpotong
        self.assertEqual(StockMovement.objects.filter(movement_type="delivery_void").count(), 0)

    def test_legacy_confirmed_sale_cancel_still_returns_stock(self):
        """Stok dipotong saat konfirmasi → surat jalan tidak memotong lagi; batal penjualan mengembalikan stok sekali."""
        s = self.make_sale(qty="5")
        services.confirm_sale(s.pk, self.users["sales"])       # v1.9.88: konfirmasi memotong stok (= alur lama)
        d = self.deliver(s)   # surat jalan transaksi lama tidak memotong stok lagi
        self.assertEqual(level(self.product, self.gsby), 5)
        self.assertTrue(d.lines.get().stock_taken_at_confirm)
        from delivery.services import void_delivery
        void_delivery(d.pk, self.users["admin"], "Salah input SJ")
        self.assertEqual(level(self.product, self.gsby), 5)
        results, errors = self._parallel(lambda: services.cancel_sale(s.pk, self.users["admin"], "Batal bersamaan"))
        self.assertEqual(errors, [])
        self.assertEqual(level(self.product, self.gsby), 10)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale_cancel").count(), 1)


class PriceEntryTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_price_must_be_entered_in_sale(self):
        self.client.login(username="sales", password=PASSWORD)
        base = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": self.product.sku, "lines-0-qty": "1", "lines-0-unit_price": "",
                "lines-0-discount_percent": "0", "action": "save"}
        r = self.client.post(reverse("sale_create"), base)
        self.assertContains(r, "Harga satuan wajib diisi")
        base["lines-0-unit_price"] = "0"
        r = self.client.post(reverse("sale_create"), base)
        self.assertContains(r, "Harga satuan harus lebih dari 0")
        r = self.client.get(reverse("sale_create"))
        self.assertNotIn('"price"', r.content.decode("utf-8"))
        self.assertEqual(Sale.objects.count(), 0)


class ProductSearchTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_search_and_permissions(self):
        url = reverse("product_search")
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.get(url + "?q=PLC").status_code, 403)
        self.client.logout()
        self.client.login(username="sales", password=PASSWORD)
        d = self.client.get(url + "?q=plc uji").json()["results"]
        self.assertEqual([x["sku"] for x in d], ["PLC-1"])
        self.assertEqual(d[0]["stock"][str(self.gsby.pk)], "10.00")
        self.assertNotIn("price", d[0])
        self.assertEqual(len(self.client.get(url + "?q=zzz").json()["results"]), 0)

    def test_unknown_or_lowercase_sku(self):
        self.client.login(username="sales", password=PASSWORD)
        base = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "1",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": "TIDAK-ADA", "lines-0-qty": "1", "lines-0-unit_price": "1000",
                "lines-0-discount_percent": "0", "action": "save"}
        r = self.client.post(reverse("sale_create"), base)
        # kode di luar katalog & price list diterima (v1.10.12: sebagai barang stok, kecuali dipilih Jasa)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Sale.objects.get().lines.get().product.track_stock)
        Sale.objects.all().delete()
        base["lines-0-product"] = "plc-1"
        base["token"] = str(uuid.uuid4())
        r = self.client.post(reverse("sale_create"), base)
        self.assertEqual(r.status_code, 302)
        s = Sale.objects.get()
        self.assertEqual(s.lines.get().product, self.product)
        r = self.client.get(reverse("sale_form", args=[s.pk]))
        self.assertContains(r, 'value="PLC-1"')


class SalePOFileTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def _sale(self):
        return Sale.objects.create(number="S-PO-1", date=timezone.localdate(), customer=self.customer,
                                   warehouse=self.gsby, customer_name=self.customer.name, branch=self.sby)

    def test_upload_download_remove(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        s = self._sale()
        self.client.login(username="sales", password=PASSWORD)
        up = reverse("sale_po_upload", args=[s.pk])
        pdf = SimpleUploadedFile("po-cust.pdf", b"%PDF-1.4 dummy", content_type="application/pdf")
        r = self.client.post(up, {"po_file": pdf})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual(s.po_file_name, "po-cust.pdf")
        self.assertEqual(SalePOFile.read(s), b"%PDF-1.4 dummy")
        # ganti file: tetap satu baris, isi baru
        self.client.post(up, {"po_file": SimpleUploadedFile("po-2.pdf", b"%PDF-1.4 kedua", content_type="application/pdf")})
        self.assertEqual((SalePOFile.objects.filter(sale=s).count(), SalePOFile.read(s)), (1, b"%PDF-1.4 kedua"))
        self.client.post(up, {"po_file": SimpleUploadedFile("po-cust.pdf", b"%PDF-1.4 dummy", content_type="application/pdf")})
        # download
        r = self.client.get(reverse("sale_po_download", args=[s.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertEqual(r.content, b"%PDF-1.4 dummy")
        # remove
        r = self.client.post(reverse("sale_po_remove", args=[s.pk]))
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertIsNone(SalePOFile.read(s))
        self.assertEqual(s.po_file_name, "")
        self.assertEqual(self.client.get(reverse("sale_po_download", args=[s.pk])).status_code, 404)

    def test_reject_bad_extension(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        s = self._sale()
        self.client.login(username="sales", password=PASSWORD)
        bad = SimpleUploadedFile("evil.exe", b"MZ", content_type="application/octet-stream")
        self.client.post(reverse("sale_po_upload", args=[s.pk]), {"po_file": bad})
        s.refresh_from_db()
        self.assertIsNone(SalePOFile.read(s))

    def test_download_requires_login(self):
        s = self._sale()
        SalePOFile.store(s, b"x", "a.pdf", "application/pdf")
        r = self.client.get(reverse("sale_po_download", args=[s.pk]))
        self.assertIn(r.status_code, (302, 403))


class DaysLateTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_days_late_property(self):
        import datetime as dt
        s = self.make_sale(qty="1")
        self.assertIsNone(s.days_late)  # draft
        services.confirm_sale(s.pk, self.users["sales"])
        s.refresh_from_db()
        self.assertIsNone(s.days_late)  # no invoice yet
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        # jatuh tempo masih di masa depan
        s.refresh_from_db()
        self.assertIsNone(s.days_late)
        # mundurkan jatuh tempo 5 hari ke belakang -> telat 5 hari
        inv.invoice_date = timezone.localdate() - dt.timedelta(days=35)
        inv.due_date = timezone.localdate() - dt.timedelta(days=5)
        inv.save()
        s.refresh_from_db()
        self.assertEqual(s.days_late, 5)
        # lunas -> tidak telat lagi
        services.add_payment(s.pk, self.users["sales"], timezone.localdate(), s.total, "transfer")
        s.refresh_from_db()
        self.assertEqual(s.payment_status, Sale.PAID)
        self.assertIsNone(s.days_late)

    def test_days_late_column_in_list(self):
        import datetime as dt
        s = self.make_sale(qty="1")
        services.confirm_sale(s.pk, self.users["sales"])
        inv, _ = create_invoice(s.pk, self.users["sales"], timezone.localdate())
        inv.invoice_date = timezone.localdate() - dt.timedelta(days=33)
        inv.due_date = timezone.localdate() - dt.timedelta(days=3)
        inv.save()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_list"))
        self.assertContains(r, "3 hari")
        self.assertContains(r, ">Telat<")


class StockBreakdownTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def _stock(self, username):
        self.client.login(username=username, password=PASSWORD)
        d = self.client.get(reverse("product_search") + "?q=PLC-1").json()["results"][0]["stock"]
        self.client.logout()
        return d

    def test_sales_sees_warehouse_stock(self):
        st = self._stock("sales")
        self.assertEqual(st[str(self.gsby.pk)], "10.00")

    def test_quotation_form_warehouse_labels(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_create"))
        codes = r.context["wh_codes"]
        self.assertEqual(codes[str(self.gsby.pk)], {"code": "SBY", "label": "SBY"})


class SaleExportTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        from django.contrib.auth.models import Group

        from accounts.models import User
        cls.sales2 = User.objects.create_user(username="sales2", password=PASSWORD, full_name="Sales Dua")
        cls.sales2.groups.add(Group.objects.get(name="sales"))
        d = dt.date(2026, 10, 5)
        cls.s1 = cls.make_sale(cls, qty="1", date=d)                       # milik 'sales'
        services.confirm_sale(cls.s1.pk, cls.users["sales"])
        cls.s2 = cls.make_sale(cls, qty="2", date=d, user=cls.sales2)      # milik 'sales2'
        services.confirm_sale(cls.s2.pk, cls.sales2)
        cls.draft = cls.make_sale(cls, qty="5", date=d)                    # draft: tidak dihitung

    def _xlsx(self, username, **params):
        import openpyxl
        self.client.login(username=username, password=PASSWORD)
        r = self.client.get(reverse("sale_export"), {"period": "month", "month": "2026-10", "fmt": "xlsx", **params})
        self.client.logout()
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        nums = [row[1] for row in wb["Transaksi"].iter_rows(values_only=True) if row and str(row[1] or "").startswith(("SO-", "GIS", "POGIS"))]
        return r, wb, nums

    def test_sales_gets_all_in_own_branch(self):
        # v1.9.85: Sales boleh menarik semua sales, tetap hanya cabangnya (s2 milik sales2 tanpa cabang → tidak ikut)
        r, wb, nums = self._xlsx("sales", sales="all")
        self.assertEqual(nums, [self.s1.number])
        self.assertIn("penjualan-2026-10-semua-sales.xlsx", r["Content-Disposition"])
        self.assertEqual(wb.sheetnames, ["Ringkasan", "Transaksi", "Rincian barang"])

    def test_admin_gets_all_or_one_sales(self):
        _, _, nums = self._xlsx("admin", sales="all")
        self.assertEqual(sorted(nums), sorted([self.s1.number, self.s2.number]))   # draft tidak ikut
        _, _, nums = self._xlsx("admin", sales=str(self.sales2.pk))
        self.assertEqual(nums, [self.s2.number])

    def test_day_year_and_pdf(self):
        _, _, nums = self._xlsx("sales", period="day", date="2026-10-05")
        self.assertEqual(nums, [self.s1.number])
        _, _, nums = self._xlsx("sales", period="day", date="2026-10-06")
        self.assertEqual(nums, [])
        _, _, nums = self._xlsx("sales", period="year", year="2026")
        self.assertEqual(nums, [self.s1.number])
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("sale_export"), {"period": "month", "month": "2026-10", "sales": "all", "fmt": "pdf"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content[:4], b"%PDF")

    def test_invalid_period_redirects(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_export"), {"period": "month", "month": "abc"})
        self.assertEqual(r.status_code, 302)

    def test_branch_choice(self):
        # v1.10.69: Admin memilih cabang → hanya penjualan cabang itu; nama cabang di judul & nama file
        from core.models import Branch
        jkt = Branch.objects.get(code="JKT")
        r, wb, nums = self._xlsx("admin", sales="all", branch=str(self.sby.pk))
        self.assertEqual(nums, [self.s1.number])
        self.assertIn("penjualan-2026-10-sby-semua-sales.xlsx", r["Content-Disposition"])
        self.assertIn(f"Cabang {self.sby.name}", wb["Ringkasan"]["A1"].value)
        _, _, nums = self._xlsx("admin", sales="all", branch="none")
        self.assertEqual(nums, [self.s2.number])
        _, _, nums = self._xlsx("admin", sales="all", branch=str(jkt.pk))
        self.assertEqual(nums, [])
        # Sales tetap terkunci ke cabangnya: parameter branch cabang lain diabaikan
        r, _, nums = self._xlsx("sales", sales="all", branch=str(jkt.pk))
        self.assertEqual(nums, [self.s1.number])
        self.assertIn("penjualan-2026-10-semua-sales.xlsx", r["Content-Disposition"])
        # cabang tidak dikenal → kembali ke daftar
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("sale_export"), {"period": "month", "month": "2026-10", "branch": "99999"})
        self.assertEqual(r.status_code, 302)

    def test_dialog_has_branch_choice(self):
        self.client.login(username="admin", password=PASSWORD)
        html = self.client.get(reverse("sale_list")).content.decode()
        self.assertIn('<select class="input" name="branch"><option value="">Semua cabang</option>', html)
        self.client.login(username="sales", password=PASSWORD)
        html = self.client.get(reverse("sale_list")).content.decode()
        self.assertNotIn('name="branch"', html)            # Sales: dropdown terkunci (disabled, tanpa name)


class SaleFromQuotationTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        from django.contrib.auth.models import Group

        from accounts.models import User
        from core.models import Branch
        from quotations import services as qs
        jkt = Branch.objects.get(code="JKT")
        cls.users["sales"].branch = cls.sby; cls.users["sales"].save()
        cls.mate = User.objects.create_user(username="mate", password=PASSWORD, full_name="Rekan SBY", branch=cls.sby)
        cls.other = User.objects.create_user(username="other", password=PASSWORD, full_name="Sales JKT", branch=jkt)
        for u in (cls.mate, cls.other):
            u.groups.add(Group.objects.get(name="sales"))
        h = {"date": timezone.localdate(), "customer": cls.customer, "customer_name": "PT Pelanggan", "attn": "",
             "phone": "", "email": "", "location": "SBY", "lamp": "-", "subject": "Q", "brand": "SIEMENS", "intro": "x",
             "price_term": "", "payment_term": "", "payment_note": "", "delivery_term": "", "extra_terms": "",
             "validity": "", "closing": "", "show_grand_total": True, "city": "Surabaya", "signer_name": "x",
             "signer_title": ""}
        line = {"product": cls.product, "type_code": "PLC-1", "description": "PLC", "qty": Decimal("2"), "uom": "PC",
                "unit_price": Decimal("1500000"), "stock_note": ""}
        cls.q_mate, _ = qs.save_quotation(cls.mate, h, [line])     # cabang SBY
        cls.q_other, _ = qs.save_quotation(cls.other, h, [line])   # cabang JKT

    def test_branch_scope_of_qtt_list(self):
        from .views import _qtt_queryset
        ids = set(_qtt_queryset(self.users["sales"]).values_list("pk", flat=True))
        self.assertIn(self.q_mate.pk, ids)            # rekan satu cabang terlihat
        self.assertNotIn(self.q_other.pk, ids)        # cabang lain tidak
        self.assertEqual(set(_qtt_queryset(self.users["admin"]).values_list("pk", flat=True)),
                         {self.q_mate.pk, self.q_other.pk})

    def test_prefill_and_link_on_save(self):
        from quotations.models import Quotation
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create") + f"?qtt={self.q_mate.pk}")
        self.assertContains(r, 'value="PLC-1"')
        self.assertContains(r, "Isian diambil dari penawaran")
        post = {"token": str(uuid.uuid4()), "date": timezone.localdate().isoformat(), "customer": self.customer.pk,
                "warehouse": self.gsby.pk, "quotation": self.q_mate.pk,
                "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-product": "PLC-1", "lines-0-qty": "2", "lines-0-unit_price": "1500000",
                "lines-0-discount_percent": "0", "action": "save"}
        r = self.client.post(reverse("sale_create"), post)
        self.assertEqual(r.status_code, 302)
        q = Quotation.objects.get(pk=self.q_mate.pk)
        self.assertIsNotNone(q.sale_id)
        self.assertEqual(q.status, Quotation.ACCEPTED)
        self.assertEqual(q.sale.salesperson, self.mate)            # Sales = pembuat QTT
        # QTT yang sudah dipakai tidak bisa dipakai lagi
        post["token"] = str(uuid.uuid4())
        r = self.client.post(reverse("sale_create"), post)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Sale.objects.count(), 1)

    def test_other_branch_qtt_rejected(self):
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_create") + f"?qtt={self.q_other.pk}", follow=True)
        self.assertContains(r, "bukan cabang Anda")


class PricingLabelTests(TestCase):
    def test_labels(self):
        from types import SimpleNamespace as NS

        from .export_report import pricing_label
        sale = NS(price_level=1, price_minus=Decimal("0"), price_up=Decimal("0"), eur_rate=Decimal("20900"))
        L = lambda **k: NS(**{"list_price": Decimal("100"), "list_currency": "EUR", "price_level": None,
                              "price_minus": None, "price_up": None, **k})
        self.assertEqual(pricing_label(L(price_level=12, price_minus=Decimal("3.5")), sale), "P12-3.5x20900")
        self.assertEqual(pricing_label(L(price_level=13), sale), "P13x20900")
        self.assertEqual(pricing_label(L(price_level=9, price_up=Decimal("3")), sale), "Up3% P9x20900")
        self.assertEqual(pricing_label(L(list_currency="SGD", price_minus=Decimal("30")), sale), "PNET-30%")
        self.assertEqual(pricing_label(L(list_price=None), sale), "MANUAL")
        self.assertEqual(pricing_label(L(price_level=7), sale, NS(ship_per_unit=Decimal("2000"))), "P7x20900+2000/PC")


class SaleDetailPricingTests(SaleMixin, TestCase):
    """v1.10.46: halaman penjualan menampilkan pricing dari penawaran (label seperti export, + dasar harga)."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_pricing_column_and_base(self):
        s = self.make_sale(qty="1")
        Sale.objects.filter(pk=s.pk).update(eur_rate=Decimal("20900"), price_level=12, price_minus=Decimal("3.5"),
                                            price_up=Decimal("0"))
        s.lines.update(list_price=Decimal("34.9"), list_currency="EUR", price_factor=Decimal("0.5465"),
                       ship_per_unit=Decimal("2000"))
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(r, "<th>Pricing</th>", html=False)
        self.assertContains(r, "P12-3.5x20900+2000/PC")
        self.assertContains(r, "P1 EUR 34.9 · faktor 0,5465")
        self.assertContains(r, "Dasar harga")
        self.assertContains(r, "Kurs EUR <b>20,900</b>")

    def test_manual_price_without_p1(self):
        s = self.make_sale(qty="1")
        r = self.client.get(reverse("sale_detail", args=[s.pk])) if self.client.login(username="sales", password=PASSWORD) else None
        self.assertContains(r, "MANUAL")
        self.assertNotContains(r, "Dasar harga")


class CrawlFindingTests(SaleMixin, TestCase):
    """v1.10.28 (hasil jelajah semua halaman): link ke halaman yang tidak boleh dibuka tidak ditampilkan."""
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_product_history_links_only_own_branch_sales(self):
        from core.models import Branch
        s = self.make_sale(qty="2")
        services.confirm_sale(s.pk, self.users["sales"])
        url = reverse("sale_detail", args=[s.pk])
        self.client.login(username="gudang", password=PASSWORD)            # cabang sama (SBY) → link
        self.assertContains(self.client.get(reverse("product_detail", args=[self.product.pk])), f'href="{url}"')
        Sale.objects.filter(pk=s.pk).update(branch=Branch.objects.get(code="JKT"))
        r = self.client.get(reverse("product_detail", args=[self.product.pk]))
        self.assertNotContains(r, f'href="{url}"')                           # cabang lain → nomor saja, bukan link 403
        self.assertContains(r, s.number)
        self.client.login(username="owner", password=PASSWORD)              # Owner boleh semua cabang
        self.assertContains(self.client.get(reverse("product_detail", args=[self.product.pk])), f'href="{url}"')

    def test_stock_format_without_warehouse_redirects(self):
        self.client.login(username="gudang", password=PASSWORD)
        r = self.client.get(reverse("stock_update_template"))
        self.assertRedirects(r, reverse("stock_import") + "?mode=update", fetch_redirect_response=False)
        r = self.client.get(reverse("stock_update_template"), {"gudang": self.gsby.pk})
        self.assertEqual(r.status_code, 200)

    def test_no_links_to_forbidden_settings_and_favicon(self):
        from django.contrib.auth.models import Group
        from accounts.models import User
        fin = User.objects.create_user(username="fin1", password=PASSWORD, branch=self.sby)
        fin.groups.add(Group.objects.get(name="finance"))
        self.client.login(username="fin1", password=PASSWORD)
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("user_list"))
        self.client.login(username="admin", password=PASSWORD)
        self.assertContains(self.client.get(reverse("dashboard")), reverse("user_list"))
        self.client.logout()
        r = self.client.get("/favicon.ico")
        self.assertEqual(r.status_code, 301)
        self.assertRegex(r["Location"], r"favicon(\.[0-9a-f]+)?\.svg$")     # produksi: nama file berversi (hash)
