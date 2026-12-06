"""Booking stok dari penawaran: stok tersedia berkurang, stok fisik tetap; lepas otomatis / ikut pesanan."""
import datetime as dt
from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.tests_base import PASSWORD, Fixtures
from inventory import booking
from inventory.models import StockBooking, StockLevel

from . import services
from . import tests as qt
from .models import Quotation


class BookingTests(Fixtures, TestCase):
    header = qt.QuotationTests.header      # helper saja (bukan subclass)
    line = qt.QuotationTests.line

    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        cls.sales2 = User.objects.create_user(username="sales2", password=PASSWORD, branch=cls.sby)
        cls.sales2.groups.add(Group.objects.get(name="sales"))

    def quo(self, qty="4", user=None):
        q, _ = services.save_quotation(user or self.users["sales"], self.header(date=timezone.localdate()),
                                       [self.line(qty=Decimal(qty))])
        return q

    def post_booking(self, q, qty, until=None):
        return self.client.post(reverse("quotation_booking", args=[q.pk]), {
            "warehouse": self.gsby.pk, f"qty-{self.product.pk}": qty,
            "valid_until": (until or timezone.localdate() + dt.timedelta(days=3)).isoformat()})

    def test_book_reduces_available_not_physical_stock(self):
        q = self.quo("4")
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.get(reverse("quotation_booking", args=[q.pk]))
        self.assertEqual(r.context["rows"][0]["default"], Decimal("4"))
        self.post_booking(q, "4")
        self.assertEqual(StockLevel.objects.get(product=self.product, warehouse=self.gsby).qty, Decimal("10"))
        self.assertEqual(booking.booked_map()[(self.product.pk, self.gsby.pk)], Decimal("4"))
        # v1.9.86: tombol & badge booking di penawaran dihapus (booking lewat menu Stok)
        self.assertNotContains(self.client.get(reverse("quotation_detail", args=[q.pk])), "Booking stok")
        self.assertContains(self.client.get(reverse("product_list")), "4 booking")
        self.assertContains(self.client.get(reverse("product_detail", args=[self.product.pk])), q.number)
        j = self.client.get(reverse("product_search"), {"q": "PLC-1"}).json()["results"][0]
        self.assertEqual(j["booked"][str(self.gsby.pk)], "4.00")
        # sales lain: tersedia 6 → booking 8 ditolak, 6 boleh
        q2 = self.quo("8", self.sales2)
        self.client.login(username="sales2", password=PASSWORD)
        r = self.client.get(reverse("quotation_booking", args=[q2.pk]))
        self.assertEqual((r.context["rows"][0]["available"], r.context["rows"][0]["default"]), (Decimal("6"), Decimal("6")))
        self.post_booking(q2, "8")
        self.assertFalse(StockBooking.objects.filter(quotation=q2).exists())
        self.post_booking(q2, "6")
        self.assertEqual(booking.booked_map()[(self.product.pk, self.gsby.pk)], Decimal("10"))
        # simpan ulang mengganti booking lama (tidak dobel)
        self.post_booking(q2, "5")
        self.assertEqual(booking.booked_map()[(self.product.pk, self.gsby.pk)], Decimal("9"))

    def test_release_rules(self):
        q = self.quo("2")
        self.client.login(username="sales", password=PASSWORD)
        self.post_booking(q, "2")
        # lewat berlaku s/d → tidak aktif lagi
        StockBooking.objects.update(valid_until=timezone.localdate() - dt.timedelta(days=1))
        self.assertEqual(booking.booked_map(), {})
        StockBooking.objects.update(valid_until=timezone.localdate())
        self.assertEqual(len(booking.booked_map()), 1)
        # ditolak → lepas
        services.set_status(q.pk, Quotation.REJECTED, self.users["sales"])
        self.assertEqual(booking.booked_map(), {})
        # lepas manual
        q2 = self.quo("2")
        self.post_booking(q2, "2")
        self.client.post(reverse("quotation_booking_release", args=[q2.pk]))
        self.assertEqual(booking.booked_map(), {})

    def test_follows_sale_until_delivered(self):
        from delivery.services import create_delivery
        from sales import services as sales_services
        q = self.quo("3")
        self.client.login(username="sales", password=PASSWORD)
        self.post_booking(q, "3", until=timezone.localdate())
        sale, _, _ = services.convert_to_sale(q.pk, self.users["sales"], self.gsby)
        b = StockBooking.objects.get()
        self.assertEqual(b.sale, sale)
        StockBooking.objects.update(valid_until=timezone.localdate() - dt.timedelta(days=5))
        self.assertEqual(booking.booked_map()[(self.product.pk, self.gsby.pk)], Decimal("3"))   # ikut pesanan: tidak kedaluwarsa
        sales_services.confirm_sale(sale.pk, self.users["sales"])
        line = sale.lines.get()
        create_delivery(self.users["gudang"], sale.pk, {"date": timezone.localdate()},
                        [{"sale_line": line, "qty": Decimal("2"), "serial_numbers": ""}])
        self.assertEqual(booking.booked_map()[(self.product.pk, self.gsby.pk)], Decimal("1"))
        create_delivery(self.users["gudang"], sale.pk, {"date": timezone.localdate()},
                        [{"sale_line": line, "qty": Decimal("1"), "serial_numbers": ""}])
        self.assertEqual(booking.booked_map(), {})

    def test_expiring_booking_reminder_in_bell(self):
        """v1.10.41: booking yang habis ≤ 2 hari lagi muncul di lonceng (tab Umum) untuk sales pembuatnya, Gudang
        cabang gudangnya, dan Owner/Admin — dihitung saat panel dibuka."""
        from core import notify
        today = timezone.localdate()
        self.client.login(username="sales", password=PASSWORD)
        q = self.quo()
        self.post_booking(q, "2", until=today + dt.timedelta(days=1))
        b_q = StockBooking.objects.get(quotation=q)
        mk = lambda **kw: StockBooking.objects.create(product=self.product2, qty=Decimal("1"), **kw)  # noqa: E731
        b_jkt = mk(warehouse=self.gjkt, customer_name="PT JKT", valid_until=today, created_by=self.sales2)
        mk(warehouse=self.gsby, customer_name="Masih lama", valid_until=today + dt.timedelta(days=5),
           created_by=self.users["sales"])
        mk(warehouse=self.gsby, customer_name="Sudah lewat", valid_until=today - dt.timedelta(days=1),
           created_by=self.users["sales"])
        mk(warehouse=self.gsby, customer_name="Dilepas", valid_until=today, created_by=self.users["sales"],
           released_at=timezone.now())
        ids = lambda name: [b.pk for b in booking.expiring(self.users[name] if name in self.users else self.sales2)]  # noqa: E731
        self.assertEqual(ids("sales"), [b_q.pk])                   # buatannya sendiri saja
        self.assertEqual(ids("sales2"), [b_jkt.pk])
        self.assertEqual(ids("gudang"), [b_q.pk])                  # gudang cabang SBY, bukan JKT
        self.assertEqual(ids("owner"), [b_jkt.pk, b_q.pk])         # urut tanggal habis
        self.assertEqual(ids("karyawan"), [])
        r = self.client.get(reverse("notif_panel"))
        self.assertContains(r, f"Booking {self.product.sku} habis besok")
        self.assertContains(r, reverse("quotation_booking", args=[q.pk]))
        self.assertEqual(self.client.get(reverse("notif_count")).json()["badge"], notify.badge(self.users["sales"]))
        self.assertGreaterEqual(notify.badge(self.users["sales"]), 1)
        self.client.login(username="gudang", password=PASSWORD)    # Gudang tidak bisa buka penawaran → detail barang
        self.assertContains(self.client.get(reverse("notif_panel")), reverse("product_detail", args=[self.product.pk]))
        # sudah jadi penjualan / diperpanjang → hilang dari pengingat
        StockBooking.objects.filter(pk=b_q.pk).update(valid_until=today + dt.timedelta(days=10))
        self.assertEqual(ids("sales"), [])
