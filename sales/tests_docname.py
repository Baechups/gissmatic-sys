"""v1.10.64: nama di surat jalan & invoice = nama di invoice → nama di surat → nama pelanggan."""
import datetime as dt

from django.test import TestCase
from django.urls import reverse

from core.tests_base import PASSWORD
from invoicing.services import create_invoice

from . import services
from .models import Customer, Sale
from .tests import SaleMixin


class DocNameTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_fallback_order(self):
        c = Customer(name="KLI Probolinggo", address="-")
        self.assertEqual(c.doc_name, "KLI Probolinggo")
        c.letter_name = "PT. KAYU LESTARI INDONESIA"
        self.assertEqual(c.doc_name, "PT. KAYU LESTARI INDONESIA")
        c.billing_name = "KAYU LESTARI INDONESIA, PT"
        self.assertEqual(c.doc_name, "KAYU LESTARI INDONESIA, PT")

    def test_sale_snapshot_and_sj_default(self):
        Customer.objects.filter(pk=self.customer.pk).update(billing_name="PELANGGAN SEJAHTERA, PT")
        self.customer.refresh_from_db()
        s = self.make_sale(date=dt.date(2026, 10, 1))
        self.assertEqual(s.customer_name, "PELANGGAN SEJAHTERA, PT")
        services.confirm_sale(s.pk, self.users["sales"])
        self.client.login(username="admin", password=PASSWORD)
        r = self.client.get(reverse("delivery_create", args=[s.pk]))
        self.assertContains(r, 'value="PELANGGAN SEJAHTERA, PT"')

    def test_sync_only_uninvoiced(self):
        old = self.make_sale(date=dt.date(2026, 10, 1))
        services.confirm_sale(old.pk, self.users["sales"])
        create_invoice(old.pk, self.users["sales"], dt.date(2026, 10, 5), tax_enabled=False)
        new = self.make_sale(date=dt.date(2026, 10, 2))
        self.customer.billing_name = "NAMA INVOICE PTE LTD"
        self.customer.save()
        self.assertEqual(services.sync_doc_name(self.customer), 1)
        old.refresh_from_db()
        new.refresh_from_db()
        self.assertEqual(old.customer_name, "PT Pelanggan")      # sudah ditagih → riwayat tetap
        self.assertEqual(new.customer_name, "NAMA INVOICE PTE LTD")
        self.assertEqual(Sale.objects.filter(customer_name="NAMA INVOICE PTE LTD").count(), 1)


class CustomerDeleteTests(SaleMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()

    def test_delete_empty_customer(self):
        c = Customer.objects.create(name="SALAH INPUT", address="-")
        c.contacts.create(name="Bpk. X")
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("customer_delete", args=[c.pk]))
        self.assertRedirects(r, reverse("customer_list"))
        self.assertFalse(Customer.objects.filter(pk=c.pk).exists())

    def test_customer_with_transaction_kept(self):
        self.make_sale()
        self.client.login(username="sales", password=PASSWORD)
        r = self.client.post(reverse("customer_delete", args=[self.customer.pk]))
        self.assertRedirects(r, reverse("customer_detail", args=[self.customer.pk]))
        self.assertTrue(Customer.objects.filter(pk=self.customer.pk).exists())

    def test_requires_post_and_permission(self):
        c = Customer.objects.create(name="SALAH INPUT", address="-")
        self.client.login(username="gudang", password=PASSWORD)
        self.assertEqual(self.client.post(reverse("customer_delete", args=[c.pk])).status_code, 403)
        self.client.login(username="sales", password=PASSWORD)
        self.assertEqual(self.client.get(reverse("customer_delete", args=[c.pk])).status_code, 405)
        self.assertTrue(Customer.objects.filter(pk=c.pk).exists())
