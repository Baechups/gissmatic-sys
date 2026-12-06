"""v1.9.96: laba kotor & komisi sales — khusus Owner."""
import datetime as dt
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.tests_base import PASSWORD
from finance.models import SupplierPO, SupplierPOLine
from returns import services as rsv

from . import profit
from . import services as ssv
from .models import Payment, Sale
from .tests import SaleMixin


class ProfitTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def po(self, price, date, product=None):
        p = product or self.product
        po = SupplierPO.objects.create(number=f"PO/T/{SupplierPO.objects.count() + 1}", branch=self.sby, date=date,
                                       supplier="Siemens")
        SupplierPOLine.objects.create(po=po, product=p, type_code=p.sku, qty=1, unit_price=Decimal(price),
                                      line_total=Decimal(price))
        return po

    def sold(self, qty="3", date=None):
        s = self.make_sale(qty=qty, date=date)
        ssv.confirm_sale(s.pk, self.users["sales"])
        return s

    def test_cost_from_po_on_or_before_sale_date(self):
        today = timezone.localdate()
        self.po("600000", today - dt.timedelta(days=30))
        self.po("700000", today + dt.timedelta(days=5))         # PO setelah tanggal jual: tidak dipakai
        c = profit.Costs()
        self.assertEqual(c.get(self.product.pk, today), Decimal("600000"))
        self.assertEqual(c.get(self.product.pk, today - dt.timedelta(days=60)), Decimal("600000"))   # belum ada: PO paling awal
        self.assertIsNone(c.get(self.product2.pk, today))

    def test_profit_returns_and_missing_cost(self):
        self.po("600000", timezone.localdate())
        s = self.sold("3")                                       # 3 × 1.000.000, HPP 3 × 600.000
        self.deliver(s)
        rsv.create_return(self.users["gudang"], s.pk, {"warehouse": self.gsby, "reason": "Salah tipe",
                                                       "settlement": "deduct"},
                          [{"sale_line": s.lines.get(), "qty": Decimal("1"), "condition": "good"}])
        s2 = self.make_sale(qty="10", product=self.product2)    # kabel tanpa PO → HPP belum ada
        ssv.confirm_sale(s2.pk, self.users["sales"])
        lines = profit.line_rows(profit.confirmed_sales(Sale.objects.all()))
        t = profit.total(lines)
        self.assertEqual((t["revenue"], t["known"], t["cost"], t["profit"]),
                         (Decimal("2125000"), Decimal("2000000"), Decimal("1200000"), Decimal("800000")))
        self.assertEqual(t["missing"], Decimal("125000"))
        self.assertEqual(round(t["margin"]), 40)
        by_cust = profit.summarize(lines, "customer")
        self.assertEqual(len(by_cust), 1)

    def test_owner_only_pages(self):
        self.po("600000", timezone.localdate())
        self.sold("2")
        for name in ("admin", "sales"):
            self.client.login(username=name, password=PASSWORD)
            self.assertEqual(self.client.get(reverse("profit_report")).status_code, 403)
            self.assertEqual(self.client.get(reverse("commission_report")).status_code, 403)
        self.client.login(username="owner", password=PASSWORD)
        for g, _ in profit.GROUPS:
            r = self.client.get(reverse("profit_report"), {"group": g})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["tot"]["profit"], Decimal("800000"))
        self.assertEqual(self.client.get(reverse("profit_report"), {"export": "xlsx"}).status_code, 200)
        self.assertContains(self.client.get(reverse("dashboard")), "Laba Kotor")

    def test_commission_from_payments(self):
        self.po("600000", timezone.localdate())
        s = self.sold("2")                                       # DPP 2.000.000, laba 800.000
        today = timezone.localdate()
        ssv.add_payment(s.pk, self.users["admin"], today, Decimal("1000000"), "transfer")   # separuh
        u = self.users["sales"]
        self.client.login(username="owner", password=PASSWORD)
        self.client.post(reverse("commission_report"), {f"rate-{u.pk}": "5", f"basis-{u.pk}": "profit"})
        u.refresh_from_db()
        self.assertEqual((u.commission_rate, u.commission_basis), (Decimal("5"), "profit"))
        rows = profit.commission(today.replace(day=1), today)
        d = next(d for d in rows if d["user"] == u)
        self.assertEqual((d["paid"], d["profit"], d["amount"]), (Decimal("1000000"), Decimal("400000"), Decimal("20000")))
        u.commission_basis = "revenue"
        u.save()
        d = next(d for d in profit.commission(today.replace(day=1), today) if d["user"] == u)
        self.assertEqual(d["amount"], Decimal("50000"))           # 5% × 1.000.000
        r = self.client.get(reverse("commission_report"))
        self.assertContains(r, "Total komisi")
        self.assertEqual(Payment.objects.count(), 1)
