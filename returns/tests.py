"""v1.9.94: retur penjualan & nota kredit, klaim garansi (RMA)."""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.exceptions import BusinessError
from core.tests_base import PASSWORD
from delivery.models import SerialNumber
from finance.models import CashEntry
from inventory.models import StockLevel
from rma import services as rsv
from rma.models import Claim
from sales import services as ssv
from sales.models import Payment, Sale
from sales.tests import SaleMixin

from . import services
from .models import SaleReturn, SaleReturnLine


def level(p, w):
    return StockLevel.objects.get(product=p, warehouse=w).qty


class ReturnTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def sold(self, qty="3", sn=""):
        s = self.make_sale(qty=qty)
        ssv.confirm_sale(s.pk, self.users["sales"])
        self.deliver(s, sn=sn)
        s.refresh_from_db()
        return s

    def ret(self, s, qty="1", settlement=SaleReturn.DEDUCT, cond=SaleReturnLine.GOOD, sn="", **kw):
        return services.create_return(self.users["gudang"], s.pk, {
            "warehouse": self.gsby, "reason": "Salah tipe", "settlement": settlement, **kw},
            [{"sale_line": s.lines.get(), "qty": Decimal(qty), "condition": cond, "serial_numbers": sn}])

    def test_good_return_restocks_and_deducts_bill(self):
        s = self.sold()
        self.assertEqual(level(self.product, self.gsby), 7)
        r = self.ret(s)
        s.refresh_from_db()
        self.assertTrue(r.number.startswith(f"NK/{timezone.localdate():%Y}/"))
        self.assertEqual(r.amount, Decimal("1000000"))
        self.assertEqual(level(self.product, self.gsby), 8)
        self.assertEqual((s.amount_paid, s.balance_due, s.payment_status), (Decimal("1000000"), Decimal("2000000"), Sale.PARTIAL))
        self.assertEqual(s.payments.get().method, Payment.RETUR)
        with self.assertRaises(BusinessError):          # potongan NK tidak bisa di-void biasa
            ssv.void_payment(s.payments.get().pk, self.users["admin"], "coba void")
        with self.assertRaises(BusinessError):          # melebihi yang sudah dikirim − diretur
            self.ret(s, qty="3")
        # batal NK: stok berkurang lagi, potongan tagihan hilang
        services.cancel_return(self.users["admin"], r.pk, "Salah input")
        s.refresh_from_db()
        self.assertEqual((level(self.product, self.gsby), s.amount_paid), (7, 0))

    def test_only_delivered_qty_returnable(self):
        s = self.make_sale(qty="3")
        ssv.confirm_sale(s.pk, self.users["sales"])
        self.assertEqual(services.returnable(s)[0][1], 0)
        self.deliver(s, "2")
        self.assertEqual(services.returnable(s)[0][1], 2)

    def test_deduct_more_than_balance_needs_credit_or_refund(self):
        s = self.sold()
        ssv.add_payment(s.pk, self.users["admin"], timezone.localdate(), s.total, "transfer")
        with self.assertRaises(BusinessError):
            self.ret(s)
        r = self.ret(s, settlement=SaleReturn.REFUND, book="kecil")
        e = CashEntry.objects.get(pk=r.cash_entry_id)
        self.assertEqual((e.amount_out, e.book), (Decimal("1000000"), "kecil"))
        services.cancel_return(self.users["admin"], r.pk, "Salah input")
        e.refresh_from_db()
        self.assertTrue(e.is_void)

    def test_credit_balance_used_as_payment(self):
        s = self.sold()
        ssv.add_payment(s.pk, self.users["admin"], timezone.localdate(), s.total, "transfer")
        self.ret(s, settlement=SaleReturn.CREDIT)
        self.assertEqual(services.customer_credit(self.customer), Decimal("1000000"))
        s2 = self.make_sale(qty="2")
        ssv.confirm_sale(s2.pk, self.users["sales"])
        with self.assertRaises(BusinessError):
            ssv.add_payment(s2.pk, self.users["admin"], timezone.localdate(), Decimal("1500000"), Payment.CREDIT)
        ssv.add_payment(s2.pk, self.users["admin"], timezone.localdate(), Decimal("1000000"), Payment.CREDIT)
        self.assertEqual(services.customer_credit(self.customer), 0)
        r = SaleReturn.objects.get()
        with self.assertRaises(BusinessError):          # saldonya sudah terpakai
            services.cancel_return(self.users["admin"], r.pk, "Salah input")

    def test_damaged_return_creates_claim_and_releases_sn(self):
        s = self.sold(qty="2", sn="SN-A\nSN-B")
        self.assertEqual(SerialNumber.objects.filter(is_active=True).count(), 2)
        r = self.ret(s, cond=SaleReturnLine.DAMAGED, sn="SN-A")
        self.assertEqual(level(self.product, self.gsby), 8)              # rusak tidak masuk stok
        c = Claim.objects.get()
        self.assertEqual((c.serial, c.sale_id, c.sale_return_id, c.status), ("SN-A", s.pk, r.pk, Claim.RECEIVED))
        self.assertIsNotNone(c.warranty_until)
        self.assertFalse(SerialNumber.objects.get(serial="SN-A").is_active)
        services.cancel_return(self.users["admin"], r.pk, "Salah input")
        self.assertFalse(Claim.objects.exists())

    def test_pages(self):
        s = self.sold()
        self.client.login(username="gudang", password=PASSWORD)
        d = self.client.get(reverse("sale_detail", args=[s.pk]))
        self.assertContains(d, "Retur barang")
        f = self.client.get(reverse("return_create", args=[s.pk]))
        self.assertEqual(f.status_code, 200)
        line = s.lines.get()
        r = self.client.post(reverse("return_create", args=[s.pk]), {
            "date": timezone.localdate().isoformat(), "warehouse": self.gsby.pk, "settlement": "deduct",
            "reason": "Pelanggan salah pesan", f"qty-{line.pk}": "1", f"cond-{line.pk}": "good"})
        ret = SaleReturn.objects.get()
        self.assertRedirects(r, reverse("return_detail", args=[ret.pk]))
        self.assertContains(self.client.get(reverse("return_list")), ret.number)
        self.assertContains(self.client.get(reverse("sale_detail", args=[s.pk])), ret.number)
        self.assertEqual(self.client.post(reverse("return_cancel", args=[ret.pk]), {"reason": "xxxxx"}).status_code, 403)
        # pembayaran: metode nota kredit tidak bisa dipilih manual
        p = self.client.get(reverse("payment_add", args=[s.pk]))
        self.assertNotIn("retur", [c[0] for c in p.context["form"].fields["method"].choices])


class ClaimTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_claim_flow_from_serial(self):
        s = self.make_sale(qty="1")
        ssv.confirm_sale(s.pk, self.users["sales"])
        self.deliver(s, sn="SN-X1")
        self.client.login(username="gudang", password=PASSWORD)
        self.assertContains(self.client.get(reverse("warranty"), {"sn": "SN-X1"}), "Buat klaim")
        g = self.client.get(reverse("claim_create"), {"sn": "SN-X1"})
        self.assertEqual(g.context["init"]["product"], self.product.sku)
        r = self.client.post(reverse("claim_create"), {"sn": "SN-X1", "product": self.product.sku, "qty": "1",
                                                       "customer": self.customer.pk, "complaint": "Mati total",
                                                       "date": timezone.localdate().isoformat()})
        c = Claim.objects.get()
        self.assertRedirects(r, reverse("claim_detail", args=[c.pk]))
        self.assertTrue(c.number.startswith("RMA-"))
        self.assertEqual(c.sale_id, s.pk)
        self.assertTrue(c.in_warranty)
        with self.assertRaises(BusinessError):          # selesai tanpa hasil
            rsv.update_claim(self.users["gudang"], c.pk, {"status": Claim.DONE})
        rsv.update_claim(self.users["gudang"], c.pk, {"status": Claim.AT_PRINCIPAL, "principal_ref": "SIE-77"})
        c.refresh_from_db()
        self.assertIsNotNone(c.sent_on)
        with self.assertRaises(BusinessError):          # diganti tanpa SN baru
            rsv.update_claim(self.users["gudang"], c.pk, {"status": Claim.DONE, "result": Claim.REPLACED})
        rsv.update_claim(self.users["gudang"], c.pk, {"status": Claim.DONE, "result": Claim.REPLACED,
                                                      "new_serial": "SN-X2"})
        self.assertEqual(list(SerialNumber.objects.filter(is_active=True).values_list("serial", flat=True)), ["SN-X2"])
        self.assertEqual(c.logs.count(), 3)
        self.assertContains(self.client.get(reverse("claim_list"), {"status": "all"}), c.number)
        self.assertContains(self.client.get(reverse("claim_detail", args=[c.pk])), "SIE-77")
