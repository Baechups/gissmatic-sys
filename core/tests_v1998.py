"""v1.9.98: paginasi bernomor + pilihan jumlah per halaman (diingat di sesi)."""
from django.test import TestCase
from django.urls import reverse

from sales.models import Customer

from .tests_base import PASSWORD, Fixtures


class PaginationTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.make_world()
        Customer.objects.bulk_create([Customer(name=f"PT Uji {i:03d}", phone="031", address="Sby") for i in range(120)])

    def test_numbered_pages_and_per_page_remembered(self):
        self.client.login(username="admin", password=PASSWORD)
        url = reverse("customer_list")
        n = Customer.objects.count()
        r = self.client.get(url)
        page = r.context["page"]
        self.assertEqual(page.paginator.per_page, 25)
        self.assertContains(r, 'aria-current="page">1<')
        self.assertContains(r, "…")
        r = self.client.get(url, {"per": "10", "page": "6"})
        page = r.context["page"]
        self.assertEqual((page.paginator.per_page, page.number), (10, 6))
        self.assertEqual(list(page.links)[:2], [1, page.paginator.ELLIPSIS])
        self.assertContains(r, '<option value="?per=10" selected>10</option>', html=False)
        # pindah filter/halaman tanpa ?per: tetap 10
        self.assertEqual(self.client.get(url, {"q": "Uji"}).context["page"].paginator.per_page, 10)
        # nilai aneh diabaikan
        self.assertEqual(self.client.get(url, {"per": "9999"}).context["page"].paginator.per_page, 10)
        self.assertEqual(self.client.get(url, {"per": "100"}).context["page"].end_index(), min(100, n))
